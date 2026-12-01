"""Candidate preparation from a frozen local manifest, without outcome labels."""
import ast
import hashlib
import json
import os
import tarfile
from pathlib import Path
import random
import re
import shutil
import subprocess

from repair_pipeline.common import tree_files, write_json, digest
from repair_pipeline.stage1_candidates.inventory import build_inventory
from scripts.compare_candidates import parse_patch
from .execution import now
from .isolation import profile, command, runtime_paths, safe_env


def sha(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()


FORBIDDEN_PARTS = {"evaluator_only", "reserved_tests", "reference_repair", "evaluation_artifacts"}
IGNORED_PARTS = {".git", "__pycache__", ".venv"}


def public_path(root, supplied):
    """Validate before reading; public context cannot escape the pinned checkout."""
    path = Path(supplied)
    if path.is_absolute() or ".." in path.parts or not path.parts or any(p.lower() in FORBIDDEN_PARTS for p in path.parts):
        raise ValueError("Unsafe or reserved public path")
    target = Path(root) / path
    if target.is_symlink() or not target.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("Public path escapes original source")
    return target


def validate_source_manifest(case):
    supplied = Path(case["base_dir"])
    if supplied.is_symlink() or not supplied.is_dir(): raise ValueError("Missing or symlinked original source")
    base = supplied.resolve()
    for current, dirs, files in os.walk(base, followlinks=False):
        if any(p.lower() in FORBIDDEN_PARTS for p in dirs + files):
            raise ValueError("Reserved material present in generation source tree")
        dirs[:] = [p for p in dirs if p not in IGNORED_PARTS]
    protected = case.get("protected_paths")
    if not isinstance(protected, list) or not protected: raise ValueError("Nonempty protected_paths required")
    for path in protected: public_path(base, path)
    visible = case.get("visible_nodes")
    if not isinstance(visible, list) or not visible: raise ValueError("Visible test nodes must be enumerated")
    for node in visible:
        path = node.split("::", 1)[0]
        target = public_path(base, path)
        if not target.is_file(): raise ValueError("Visible node does not name an existing test file")
        if not any(path == p or path.startswith(p.rstrip("/") + "/") for p in protected):
            raise ValueError("Visible test file is not protected")
    for path in case.get("context_files", []):
        if not public_path(base, path).is_file(): raise ValueError("Missing context file")
    for snippet in case.get("context_snippets", []):
        if not public_path(base, snippet["path"]).is_file(): raise ValueError("Missing context snippet source")
        if type(snippet.get("start_line")) is not int or type(snippet.get("end_line")) is not int or snippet["start_line"] < 1 or snippet["end_line"] < snippet["start_line"]:
            raise ValueError("Invalid snippet span")
    # Protect discovery/configuration files even if omitted from user declarations.
    automatic = [p.relative_to(base).as_posix() for p in base.rglob("conftest.py") if not any(part in IGNORED_PARTS for part in p.relative_to(base).parts)]
    automatic += [p for p in ("pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml") if (base / p).is_file()]
    return base, sorted(set(protected + automatic))


def validate_archive(case, base, protected):
    """Bind every Python file and protected resource to the frozen original tar."""
    archive = case.get("archive")
    if not archive or not archive.get("sha256") or not archive.get("path"):
        raise ValueError("Pinned source archive and checksum required")
    path = Path(archive["path"])
    if not path.is_file() or path.is_symlink(): raise ValueError("Pinned source archive unavailable")
    if sha(path) != archive["sha256"]: raise ValueError("Pinned archive checksum mismatch")
    base_files = tree_files(base)
    def relevant(name):
        return name.endswith(".py") or any(name == p or name.startswith(p.rstrip("/") + "/") for p in protected)
    actual = {p: value for p, value in base_files.items() if relevant(p)}
    expected = {}
    with tarfile.open(path, "r:*") as tar:
        members = tar.getmembers()
        roots = {Path(m.name).parts[0] for m in members if Path(m.name).parts}
        if len(roots) != 1: raise ValueError("Source archive must have one repository prefix")
        for member in members:
            parts = Path(member.name).parts
            if Path(member.name).is_absolute() or ".." in parts: raise ValueError("Unsafe archive path")
            relative = Path(*parts[1:]).as_posix() if len(parts) > 1 else ""
            if any(p.lower() in FORBIDDEN_PARTS for p in parts): raise ValueError("Reserved material in source archive")
            if relative and relevant(relative):
                if member.issym() or member.islnk(): raise ValueError("Symlink in source archive")
                if member.isfile():
                    if relative in expected: raise ValueError("Duplicate source archive path")
                    stream = tar.extractfile(member)
                    expected[relative] = hashlib.sha256(stream.read()).hexdigest()
    if not expected or actual != expected:
        missing = sorted(set(expected) - set(actual)); extra = sorted(set(actual) - set(expected))
        changed = sorted(k for k in set(actual) & set(expected) if actual[k] != expected[k])
        raise ValueError("Original/archive mismatch: " + json.dumps({"missing": missing[:10], "extra": extra[:10], "changed": changed[:10]}))
    return {"archive_sha256": archive["sha256"], "declared_commit": case["base_commit"], "checked_files": actual,
            "scope": "all Python files and protected resources; archive checksum binds original snapshot"}


def prepare(case, output, seed):
    output = Path(output).resolve(); output.mkdir(parents=True, exist_ok=False)
    write_json(output / "input_case.json", case)
    started = now()
    try:
        result = _prepare(case, output, seed)
    except Exception as error:
        write_json(output / "preparation_status.json", {"id": case.get("issue_id", "unknown") + ".prepare", "producer": "script", "timestamp": now(), "started_at": started, "status": "incomplete", "eligible": False, "reason": type(error).__name__ + ": " + str(error)})
        raise
    write_json(output / "preparation_status.json", {"id": case["issue_id"] + ".prepare", "producer": "script", "timestamp": now(), "started_at": started, "status": "complete", "eligible": result["eligible"]})
    return result


def _public_support_sources(case):
    """Validate and snapshot shared fixture documentation before any execution."""
    support_root = Path(__file__).with_name('support').resolve()
    reserved = {'issue'} | {f'context{i:02d}' for i, _ in enumerate(case.get('context_files', []))}
    reserved |= {f'snippet{i:02d}' for i, _ in enumerate(case.get('context_snippets', []))}
    result = []
    for document in case.get('public_support_documents', []):
        source_id = document.get('source_id')
        if not isinstance(source_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}', source_id):
            raise ValueError('Unsafe public support source ID')
        if source_id in reserved:
            raise ValueError('Duplicate or reserved public support source ID')
        reserved.add(source_id)
        path = Path(document['path'])
        if path.is_symlink() or not path.resolve().is_relative_to(support_root):
            raise ValueError('Shared support document is outside the bundled support directory')
        if sha(path) != document['sha256']:
            raise ValueError('Shared support documentation changed after freeze')
        result.append({'source_id': source_id, 'path': 'execution_helpers/' + path.name,
                       'content': path.read_text()})
    return result


def _prepare(case, output, seed):
    support_sources = _public_support_sources(case)
    base, protected_paths = validate_source_manifest(case)
    pin = validate_archive(case, base, protected_paths)
    write_json(output / "original_pin.json", pin)
    if len(case['candidates'])!=2: raise ValueError('This frozen comparison uses exactly two candidates')
    original=output/'checkouts/original'
    before={path: value for path, value in tree_files(base).items() if Path(path).name != ".DS_Store"}
    shutil.copytree(base,original,ignore=shutil.ignore_patterns('.git','__pycache__','.venv','*.pyc','.DS_Store'))
    if tree_files(original)!=before: raise ValueError('Original copy mismatch')
    checkouts={'original':str(original)}
    labels=['C01','C02']
    random.Random(str(seed)+':'+case['issue_id']).shuffle(labels)
    frozen=sorted(case['candidates'],key=lambda c:sha(c['patch']))
    candidates=[]; parsed={}; exclusions=[]
    for candidate_id,entry in zip(labels,frozen):
        patch=Path(entry['patch']); text=patch.read_text(); diffs=parse_patch(text)
        for difference in diffs:
            for changed_path in (difference.get('old_path'), difference.get('new_path')):
                if changed_path: public_path(original, changed_path)
        if any(any(p and (p==protected or p.startswith(protected+'/'))
                   for p in (d.get('old_path'),d.get('new_path')))
               for d in diffs for protected in protected_paths):
            exclusions.append({'candidate_id':candidate_id,'reason':'protected_file_modified'}); continue
        target=output/'checkouts'/candidate_id
        shutil.copytree(original,target)
        applied=subprocess.run(['git','apply','--check',str(patch.resolve())],cwd=target,capture_output=True,text=True,timeout=30)
        if applied.returncode:
            exclusions.append({'candidate_id':candidate_id,'reason':'patch_does_not_apply','stderr':applied.stderr}); continue
        subprocess.run(['git','apply',str(patch.resolve())],cwd=target,check=True,capture_output=True,timeout=30)
        patch_out=output/(candidate_id+'.patch'); patch_out.write_text(text)
        checkouts[candidate_id]=str(target); parsed[candidate_id]=diffs
        candidates.append({'candidate_id':candidate_id,'patch':str(patch_out),'sha256':sha(patch_out),'checkout':str(target),
                           'private_provenance':entry.get('source','local supplied patch')})
    inventory,accounting=build_inventory(original,candidates,parsed)
    write_json(output/'inventory.json',{'units':inventory,'hunk_accounting':accounting})
    visible={'mode':case['visible_mode'],'nodes':case['visible_nodes'],'protected_paths':protected_paths}
    write_json(output/'visible_test_manifest.json',visible)
    worker=Path(__file__).with_name('visible_worker.py').resolve()
    runtimes=runtime_paths(case['python']); executions=[]
    for label,checkout in checkouts.items():
        for repeat in (1,2):
            out=output/'eligibility'/f'{label}-{repeat}';out.mkdir(parents=True)
            cfg=out/'visible.json';write_json(cfg,visible)
            policy=out/'policy.sb';policy.write_text(profile([checkout,out,worker,*runtimes],[out],'none'))
            argv=command(policy,[case['python'],str(worker),str(cfg)])
            snapshot=tree_files(checkout);start=now()
            try:
                result=subprocess.run(argv,cwd=checkout,env=safe_env(out),capture_output=True,text=True,timeout=120)
                stdout,stderr=result.stdout,result.stderr
                lines=[s.split('=',1)[1] for s in stdout.splitlines() if s.startswith('COMPARISON_VISIBLE_RECEIPT=')]
                receipt=json.loads(lines[-1]) if len(lines)==1 and result.returncode==0 else {'evaluation_status':'unknown'}
                if tree_files(checkout)!=snapshot: receipt={'evaluation_status':'unknown','reason':'source_mutation'}
            except subprocess.TimeoutExpired as error:
                stdout,stderr=str(error.stdout or ''),str(error.stderr or '')
                receipt={'evaluation_status':'unknown','reason':'timeout'}
            record={'id':case['issue_id']+'.visible.'+label+'.'+str(repeat),'producer':'script','candidate_id':label,
                    'repeat':repeat,'started_at':start,'ended_at':now(),'receipt':receipt,'argv':argv,
                    'source_before':snapshot,'source_after':tree_files(checkout)}
            (out/'stdout.log').write_text(stdout);(out/'stderr.log').write_text(stderr);write_json(out/'execution.json',record)
            executions.append(record)
    eligible=len(candidates)==2 and all(e['receipt'].get('evaluation_status')=='pass' for e in executions)
    collections=[e['receipt'].get('nodes') for e in executions]
    if not collections or not collections[0] or any(c!=collections[0] for c in collections): eligible=False
    sources=[]
    for i,path in enumerate(case['context_files']):
        sources.append({'source_id':f'context{i:02d}','path':path,'content':public_path(original, path).read_text()})
    for i,snippet in enumerate(case.get('context_snippets',[])):
        lines=public_path(original, snippet['path']).read_text().splitlines()
        sources.append({'source_id':f'snippet{i:02d}','path':snippet['path'],
                        'content':'\n'.join(lines[snippet['start_line']-1:snippet['end_line']])})
    # Shared fixture documentation supplies an execution capability, not an oracle.
    sources.extend(support_sources)
    anonymous=[]
    for c in candidates:
        anonymous.append({'candidate_id':c['candidate_id'],'patch':Path(c['patch']).read_text(),
            'changed_functions':[u for u in inventory if c['candidate_id'] in u['alternatives']],
            'hunks':[h for u in inventory for h in u['alternatives'].get(c['candidate_id'],{}).get('hunks',[])]})
    prepared={'issue_id':case['issue_id'],'cohort':case.get('cohort','development'),'base_commit':case['base_commit'],
        'public_context':{'issue':case['issue'],'sources':sources,'existing_tests':case['visible_nodes']},
        'candidates':anonymous,'candidate_order':['C01','C02'],'order_seed':str(seed),
        'checkouts':checkouts,'python':case['python'],'network':case.get('network','none'),
        'eligible':eligible,'exclusions':exclusions,'prepared_at':now(),'source_snapshots':{k:tree_files(v) for k,v in checkouts.items()},
        'input_manifest_sha256':digest(case),'original_pin':pin,'selection_visible_collection':collections[0] if collections else []}
    if case.get('execution_support'):
        prepared['execution_support'] = case['execution_support']
    write_json(output/'prepared_case.json',prepared)
    write_json(output/'candidate_manifest.json',{'candidates':candidates,'order_seed':str(seed),'candidate_order':['C01','C02']})
    return prepared
