"""Configuration-driven stages and conservative experiment launch gates."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import random
import sys

from repair_pipeline.common import digest, tree_files, write_json
from .engine import generate, validate_budgets
from .execution import ScenarioExecutor, now
from .preparation import prepare
from .provider import CodexProvider
from .selection import derive_selection


def read(path): return json.loads(Path(path).read_text())
def file_hash(path): return hashlib.sha256(Path(path).read_bytes()).hexdigest()
def rows(path):
    return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()] if Path(path).exists() else []
def append(path,row):
    with Path(path).open('a') as handle: handle.write(json.dumps(row,sort_keys=True)+'\n')


def final_gate(protocol, study):
    """Never turn absent final resources or protocol evidence into permission."""
    if protocol.get('cohort')!='final': return []
    errors=[]; budget=protocol.get('final_budget') or {}
    for key in ('max_total_tokens','max_cost_usd'):
        if type(budget.get(key)) not in (int,float) or budget[key]<=0: errors.append('Final recorded '+key+' required')
    for key in ('development_complete','all_arms_work','independent_controls_valid','measured_cost_available','protocol_frozen'):
        if protocol.get('final_prerequisites',{}).get(key) is not True: errors.append('Final prerequisite missing: '+key)
    runs=len(study.get('cases',[]))*protocol.get('repetitions',0)*3
    if runs*protocol['budgets']['max_total_tokens']>budget.get('max_total_tokens',0): errors.append('Planned batch does not fit token cap')
    estimate=study.get('measured_cost_estimate_usd')
    if type(estimate) not in (int,float) or estimate<0 or estimate>budget.get('max_cost_usd',0): errors.append('Measured batch cost estimate missing or exceeds cap')
    if not study.get('frozen_eligible_manifest_sha256'): errors.append('Frozen eligible manifest checksum missing')
    if not study.get('label_blind_order_seed'): errors.append('Label-blind case-order seed missing')
    errors.append('Final launcher disabled in development release pending audited resource/isolation calibration')
    return errors


def select(run_dir, output):
    run_dir=Path(run_dir); run=read(run_dir/'run.json')
    selected=derive_selection(run['candidate_order'],run['final_tests'],rows(run_dir/'reviews.jsonl'),rows(run_dir/'raw_runs.jsonl'),
        run_id=run['run_id'],condition=run['condition'],required_repeats=2,run_status=run['status'])
    selected.update(id=run['run_id']+'.selection',record_type='selection',issue_id=run['issue_id'],
        repetition=run['repetition'],producer='script',timestamp=now(),frozen_at=now(),
        final_suite_frozen_at=run.get('final_suite_frozen_at'),run_status=run['status'])
    write_json(output,selected)
    return selected


def generate_stage(case_path, protocol_path, provider_path, output, *, condition, repetition,
                   boundary_path, evaluation_manifest):
    case,protocol=read(case_path),read(protocol_path)
    if not case.get('eligible'): raise ValueError('Candidate pair has not passed the selection-visible suite')
    if not read(boundary_path).get('verified'): raise ValueError('OS boundary preflight did not pass')
    if case.get('execution_support') and protocol['budgets'].get('max_processes_per_scenario', 1) != 5:
        raise ValueError('Native C support requires five controlled launch slots per scenario')
    sealed=read(evaluation_manifest)
    frozen=sealed.get('evaluation_suite_frozen_at',sealed.get('frozen_at'))
    if not frozen: raise ValueError('Independent evaluation must be frozen before generation')
    if datetime.fromisoformat(frozen)>datetime.now(timezone.utc): raise ValueError('Evaluation freeze timestamp is in the future')
    if case['issue_id'] not in {c['issue_id'] for c in sealed.get('cases',[])}: raise ValueError('Evaluation definition does not cover this case')
    for item in sealed.get('allowed_sources',[])+sealed.get('fixture_files',[]):
        if file_hash(item['path'])!=item['sha256']: raise ValueError('Frozen evaluator input changed')
    case['evaluation_manifest_sha256']=file_hash(evaluation_manifest)
    case['candidate_order']=sorted(case['candidate_order'])
    case['order_seed']=str(case['order_seed'])+':repetition:'+str(repetition)
    random.Random(case['issue_id']+':'+case['order_seed']).shuffle(case['candidate_order'])
    if protocol.get('cohort')=='final': raise ValueError('Use the gated final launcher; standalone final generation disabled')
    for version,checkout in case['checkouts'].items():
        if tree_files(checkout)!=case['source_snapshots'][version]: raise ValueError('Pinned source changed: '+version)
    output=Path(output).resolve(); output.parent.mkdir(parents=True,exist_ok=True)
    provider=None if condition=='B0' else CodexProvider(read(provider_path),output.parent/(output.name+'-transport'),validate_budgets(protocol),boundary_verified=True)
    executor=ScenarioExecutor(case['checkouts'],case['python'],output.parent/(output.name+'-executions'),
        network=case.get('network','none'),isolation_verified=True,
        timeout=protocol['budgets']['process_timeout_seconds'],max_processes=protocol['budgets']['max_processes'],
        support_manifest=case.get('execution_support'))
    return generate(case,protocol,condition,repetition,provider,executor,output)


def replay(run_dir, case_path, output, *, max_processes, boundary_path):
    """Replay frozen admitted versions into NEW evidence, without a model/evaluator."""
    run_dir=Path(run_dir); run=read(run_dir/'run.json');case=read(case_path)
    if not read(boundary_path).get('verified'): raise ValueError('OS boundary preflight required')
    required=len(run['final_tests'])*len(case['checkouts'])*2*(5 if case.get('execution_support') else 1)
    if not 0<max_processes<=60 or required>max_processes: raise ValueError('Replay cap cannot fit required fresh repeats')
    for key,path in case['checkouts'].items():
        if tree_files(path)!=case['source_snapshots'][key]: raise ValueError('Replay source pin mismatch')
    reviews=rows(run_dir/'reviews.jsonl')
    for test in run['final_tests']:
        if hashlib.sha256(test['source'].encode()).hexdigest()!=test['test_sha256']: raise ValueError('Frozen test source mismatch')
        if not any(r['test_version_id']==test['test_version_id'] and r.get('verdict')=='admit' and r.get('test_sha256')==test['test_sha256'] for r in reviews):
            raise ValueError('Replay needs matching admitted review')
    output=Path(output);output.mkdir(parents=True,exist_ok=False)
    executor=ScenarioExecutor(case['checkouts'],case['python'],output/'processes',max_processes=max_processes,
        network=case.get('network','none'),isolation_verified=True,support_manifest=case.get('execution_support'))
    for test in run['final_tests']:
        for version in case['checkouts']:
            for repeat in (1,2): append(output/'replay_runs.jsonl',executor(test,version,repeat,'replay'))
    result={'kind':'bounded_replay','producer':'script','model_calls':0,'original_run_id':run['run_id'],
            'processes':executor.processes,'status':'complete','does_not_count_as_generation_trial':True}
    write_json(output/'replay.json',result);return result


def run(study_path, output):
    study=read(study_path); protocol=read(study['protocol']);validate_budgets(protocol)
    batch=protocol.get('batch_budget') or {}
    planned_generated=len(study['cases'])*protocol.get('repetitions',0)*len([a for a in protocol['conditions'] if a!='B0'])
    for key,needed in [('max_generation_runs',planned_generated),('max_model_requests',planned_generated*protocol['budgets']['max_calls']),
                       ('max_total_tokens',planned_generated*protocol['budgets']['max_total_tokens'])]:
        if type(batch.get(key)) is not int or batch[key]<needed:
            raise ValueError('Planned batch exceeds or lacks configured '+key)
    errors=final_gate(protocol,study)
    if errors: raise ValueError('; '.join(errors))
    output=Path(output).resolve(); output.mkdir(parents=True,exist_ok=False)
    write_json(output/'protocol.json',protocol);write_json(output/'study.json',study)
    repository=Path(__file__).resolve().parents[1]
    implementation=output/'implementation'
    code_files={}
    for folder in ('repair_comparison','repair_pipeline'):
        for source in sorted((repository/folder).rglob('*')):
            if source.is_file() and source.suffix in ('.py','.txt') and '__pycache__' not in source.parts:
                relative=source.relative_to(repository);target=implementation/relative
                target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,target)
                code_files[str(relative)]=file_hash(source)
    for name in ('scripts/__init__.py','scripts/compare_candidates.py'):
        target=implementation/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(repository/name,target)
        code_files[name]=file_hash(repository/name)
    write_json(output/'implementation_manifest.json',{'producer':'script','timestamp':now(),'code_commit':None,
        'reason':'Workspace is not a Git checkout; exact source snapshots replace unavailable commit/diff metadata',
        'files':code_files})
    (output/'verify_bundle.py').write_text('import sys\nfrom pathlib import Path\nsys.path.insert(0,str(Path(__file__).parent/"implementation"))\nfrom repair_comparison.bundle import verify_bundle\nimport json\nr=verify_bundle(sys.argv[1]);print(json.dumps(r,indent=2));raise SystemExit(r["exit_status"])\n')
    for name in ('cases','contrasts','plans','reviews','raw_runs','selections','usage','independent_evaluation','audit_labels','exclusions','interventions','isolation'):
        (output/(name+'.jsonl')).touch()
    for name in ('generated_tests','prompts_and_model_settings','audit_packets'): (output/name).mkdir()
    manifest={'producer':'script','started_at':now(),'planned_runs':[],'attempted_runs':[],
        'blockers':list(study.get('blockers',[])),'generation_access_ended':False,'protocol_frozen_at':protocol['frozen_at']}
    # Freeze the entire declared development order before any execution.
    for entry in study['cases']:
        case=read(entry['path'])
        for rep in range(1,protocol['repetitions']+1):
            order=['C01','C02'];random.Random(case['issue_id']+':'+str(study['order_seed'])+':repetition:'+str(rep)).shuffle(order)
            for arm in protocol['conditions']:
                manifest['planned_runs'].append({'run_id':f"{case['issue_id']}.{arm}.r{rep}",'issue_id':case['issue_id'],
                    'condition':arm,'repetition':rep,'candidate_order':order})
    write_json(output/'execution_manifest.initial.json',manifest)
    candidate_rows=[];visible_rows=[]
    evaluation_manifest=Path(study['evaluation_manifest'])
    shutil.copyfile(evaluation_manifest,output/'sealed_evaluation_manifest.json')
    try:
        for entry in study['cases']:
            config=read(entry['path']); issue=config['issue_id']
            try:
                case=prepare(config,output/'prepared'/issue,study['order_seed'])
                candidate_rows.append(read(output/'prepared'/issue/'candidate_manifest.json'))
                visible_rows.append({'issue_id':issue,**read(output/'prepared'/issue/'visible_test_manifest.json')})
                append(output/'cases.jsonl',{'id':issue,'record_type':'case','issue_id':issue,'cohort':config.get('cohort','development'),
                    'producer':'script','timestamp':now(),'eligible':case['eligible'],'status':'eligible' if case['eligible'] else 'ineligible',
                    'reason':None if case['eligible'] else 'selection_visible_suite_or_pool_failed','base_commit':config['base_commit']})
            except Exception as error:
                append(output/'cases.jsonl',{'id':issue,'issue_id':issue,'cohort':'development','eligible':False,'producer':'script',
                    'timestamp':now(),'reason':'preparation_error','detail':str(error)})
                manifest['blockers'].append(issue+': preparation_error: '+str(error));continue
            if not case['eligible']:
                manifest['blockers'].append(issue+': eligibility incomplete/failed; no replacement pair');continue
            for plan in [p for p in manifest['planned_runs'] if p['issue_id']==issue]:
                arm=plan['condition'];run_id=plan['run_id']
                if arm!='B0' and not study.get('generation_enabled',False): continue
                manifest['attempted_runs'].append(run_id)
                dest=output/'runs'/run_id
                try:
                    result=generate_stage(output/'prepared'/issue/'prepared_case.json',study['protocol'],study['provider'],dest,
                        condition=arm,repetition=plan['repetition'],boundary_path=study['boundary_report'],evaluation_manifest=evaluation_manifest)
                except Exception as error:
                    # A stage attempt remains accounted even if the first model
                    # request never starts. Never reconstruct missing responses.
                    dest.mkdir(parents=True,exist_ok=True)
                    if (dest/'run.json').exists(): raise
                    result={'run_id':run_id,'issue_id':issue,'condition':arm,'repetition':plan['repetition'],
                        'producer':'script','status':'invalid','started_at':now(),'ended_at':now(),'candidate_order':plan['candidate_order'],
                        'order_seed':str(study['order_seed'])+':repetition:'+str(plan['repetition']),
                        'final_tests':[],'final_suite_frozen_at':None,'calls':0,'processes':0,'budgets':protocol['budgets'],
                        'usage':{'usage_complete':False},'invalid_run_reasons':['preflight: '+str(error)]}
                    write_json(dest/'run.json',result)
                selection=select(dest,dest/'selection.json');append(output/'selections.jsonl',selection)
                if result['status']!='complete':
                    manifest['blockers'].append(run_id+': '+result['status']+' '+str(result.get('invalid_run_reasons')))
                    # Unknown usage disables later model calls across this batch.
                    if not result.get('usage',{}).get('usage_complete',False): study['generation_enabled']=False
    except BaseException as error:
        manifest['blockers'].append(type(error).__name__+': '+str(error))
    finally:
        attempted=set(manifest['attempted_runs'])
        manifest['blocked_runs']=[dict(p,reason='; '.join(manifest['blockers']) or 'Generation explicitly disabled') for p in manifest['planned_runs'] if p['run_id'] not in attempted]
        manifest.update(generation_access_ended=True,ended_at=now())
        write_json(output/'execution_manifest.json',manifest)
        write_json(output/'candidate_manifest.json',{'cases':candidate_rows})
        write_json(output/'visible_test_manifest.json',{'cases':visible_rows})
        from .reporting import generate_report
        from .bundle import export_bundle
        generate_report(output)
        return export_bundle(output)
