"""Build/verify a source-and-public-evidence handoff using only Python's stdlib.

Usage: python3.11 scripts/build_handoff.py build --output /path/handoff.zip
       python3.11 scripts/build_handoff.py verify /path/handoff.zip

This is deliberately not a complete experiment rerun bundle. The allowlist is
also applied during verification; nothing is extracted or executed by this tool.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "HANDOFF_MANIFEST.json"
POLICY = "patch-diff-source-public-evidence-v2"
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_MEMBERS = 5000
ROOT_FILES = frozenset({
    ".gitignore", "AGENTS.md", "README.md", "PLAN.md", "RUN_STATUS.json", "MIDTERM.md",
    "LITERATURE.md", "METHODOLOGY.tex", "METHODOLOGY.bib",
    "PROPOSAL_OPENING.tex", "PROPOSAL_OPENING_ADDITIONS.bib",
    "PROGRESS_SUMMARY.txt", "midterm_report.tex", "midterm_report_validation.json",
    "requirements-data.txt", "requirements-pilot.txt", "HANDOFF.txt",
    "EXPERIMENT_SETUP.txt", "PROJECT_UPDATE.txt", "HANDOFF_VALIDATION.json", "METHOD_PIPELINE.md",
})
# Each new source directory and filename is named explicitly. In particular,
# examples only contains the fixture generator, never its generated private data.
PIPELINE_DIR_FILES = {
    "repair_pipeline": frozenset({"__init__.py", "__main__.py", "codex_adapter.py", "common.py",
                                  "execution.py", "pipeline.py", "probe_worker.py", "providers.py",
                                  "unittest_receipt.py"}),
    "repair_pipeline/prompts": frozenset({"discover.txt", "design.txt", "review.txt", "revise.txt"}),
    "repair_pipeline/stage1_candidates": frozenset({"__init__.py", "inventory.py", "README.md"}),
    "repair_pipeline/stage2_differences": frozenset({"__init__.py", "schemas.py", "README.md"}),
    "repair_pipeline/stage3_selection": frozenset({"__init__.py", "selector.py", "README.md"}),
    "repair_pipeline/stage4_evaluation": frozenset({"__init__.py", "__main__.py", "comparison.py", "evaluator.py", "README.md"}),
    "examples/pipeline": frozenset({"create_demo.py", "fixture_model.py", "run_demo.py", "README.txt"}),
    "configs/pipeline": frozenset({"protocol.json", "case.example.json", "provider.codex.example.json"}),
}
DEVELOPMENT_DIRECTORY = "development/006-modular-method"
DEVELOPMENT_FILES = frozenset({"README.md", "scope.json", "validation.json", "engineering-validation.log", "criticism.json"})
PIPELINE_REQUIRED = frozenset(
    directory + "/" + name for directory, names in PIPELINE_DIR_FILES.items() for name in names
) | frozenset({
    "METHOD_PIPELINE.md", "tests/test_pipeline_candidates.py", "tests/test_pipeline_codex_adapter.py",
    "tests/test_pipeline_evaluation.py", "tests/test_pipeline_execution.py", "tests/test_pipeline_generation.py",
    "tests/test_pipeline_orchestration.py", "tests/test_pipeline_provider.py",
})
REQUIRED = frozenset({
    "AGENTS.md", "README.md", "PLAN.md", "RUN_STATUS.json", "HANDOFF.txt",
    "EXPERIMENT_SETUP.txt", "PROJECT_UPDATE.txt", "scripts/build_handoff.py",
    "tests/test_handoff_package.py", "configs/study.example.json", "HANDOFF_VALIDATION.json",
    "scripts/__init__.py", "scripts/compare_candidates.py",
    "scripts/evaluate_midterm_requests.py", "scripts/evaluate_native.py",
    "scripts/evaluate_testbench_quality.py", "scripts/fetch_midterm_requests.py",
    "scripts/fetch_pilot.py", "scripts/generate_midterm_requests.py",
    "scripts/generate_midterm_requests_v2.py", "scripts/prepare_repositories.py",
    "scripts/run_baseline.py", "scripts/run_baseline_midterm_requests.py",
    "scripts/run_midterm_tests.py", "scripts/run_model_stage.py",
    "scripts/run_python_artifact.py", "scripts/selection.py",
    "scripts/summarize_generation.py", "scripts/summarize_midterm.py",
    "scripts/verify_midterm.py", "tests/test_baseline_parser.py",
    "tests/test_compare_candidates.py", "tests/test_generated_harness.py",
    "tests/test_native_evaluator.py", "tests/test_requests_evaluator.py",
    "tests/test_run_midterm_tests.py", "tests/test_selection.py",
    "tests/test_testbench_quality.py",
    "experiments/003-harness-correction/ordinary/final_tests.py",
    "experiments/003-harness-correction/difference/final_tests.py",
    "experiments/004-midterm-pilot/results-summary.json",
    "experiments/004-midterm-pilot/generation-summary.json",
    "experiments/004-midterm-pilot/summary_midterm_requests.json",
    "experiments/003-harness-correction/results.json",
    "experiments/003-harness-correction/native-evaluation-attempt2.json",
    "experiments/004-midterm-pilot/artifacts/psf__requests-5414/results.json",
    "experiments/004-midterm-pilot/artifacts/psf__requests-5414/native-evaluation-attempt1.json",
    "experiments/004-midterm-pilot/artifacts/psf__requests-6028/results.json",
    "experiments/004-midterm-pilot/artifacts/psf__requests-6028/native-evaluation-attempt1.json",
    "experiments/004-midterm-pilot/testbench-quality.json",
}) | PIPELINE_REQUIRED
EXPERIMENTS = (
    "001-feasibility", "002-generation-pilot", "003-harness-correction",
    "004-midterm-pilot",
)
EXP_FILES = frozenset({
    "RESEARCH_LOG.md", "method-review.md", "results-review.md", "evaluator-review.md",
    "baseline-selections.json", "screening.json", "verification.json", "config.json",
    "assertion-review.json", "generation-freeze.json", "selection-lock.json",
    "evaluation-input-lock.json", "results.json", "stop-status.json",
    "PLAN-before-midterm.md", "SCREENING_LOG_midterm_requests.md",
    "generation-engineering-correction.json", "generation-summary.json",
    "native-requests-evaluator-protocol.json", "native-requests-evaluator-review.md",
    "related-work-check.md", "requirements_midterm_requests.txt",
    "requirements_native_requests.txt", "results-summary.json",
    "screening_midterm_requests.json", "structural-difference-method.md",
    "summary_midterm_requests.json", "sympy-difference-map.json",
    "testbench-quality-protocol.json", "testbench-quality.json",
    "native-evaluation.json", "native-evaluation-attempt2.json",
})
ARMS = frozenset({"ordinary", "difference"})
ARM_FILES = frozenset({"final_tests.py", "assertion-proposals.json", "assertions.json", "proposal.json"})
GEN_CASE_FILES = frozenset({"assertion-review.json", "protocol-freeze.json", "generation-freeze.json", "generation-freeze-v1.json"})
CASE_FILES = frozenset({"results.json", "selection-lock.json", "evaluation-input-lock.json", "available_nodes.json", "native-evaluation-attempt1.json", "native-evaluation-attempt2.json"})
PUBLIC_FILES = frozenset({"issue.json", "candidate_order.json", "base_code_midterm_requests.json"})
CASE_RE = re.compile(r"(?:sympy__sympy|psf__requests)-[0-9]+\Z")
PATCH_RE = re.compile(r"[0-9a-f]{12,64}\.patch\Z")
TEST_RUN_RE = re.compile(r"test_[A-Za-z0-9_]+-(?:base|[0-9a-f]{12})-r[12]\.(?:json|txt|xml)\Z")
BASELINE_RE = re.compile(r"(?:base|[0-9a-f]{12})(?:-repeat[12])?\.(?:json|txt|xml)\Z")
SENSITIVE_KEYS = frozenset({"threadid", "sessionid", "conversationid", "apikey", "accesstoken", "refreshtoken", "authtoken"})
SCOPE = (
    "Source, modular-pipeline synthetic engineering fixtures, and selected frozen public evidence for code review and handoff; "
    "not a complete rerun bundle or an assertion of benchmark reproduction. "
    "Original files are byte-preserved and may contain historical local paths "
    "and references to intentionally omitted evidence."
)
OMISSIONS = [
    "All hidden files/directories except the explicitly included root .gitignore; dependency environments, runtimes and caches.",
    "All work/ and sources/ trees, source archives, downloaded repositories and existing ZIPs.",
    "All data/evaluator_only/ and private source data; raw native evaluator execution artifacts.",
    "All model stage/run directories: events, raw responses, prompts, input, stdout/stderr, invocation and metadata files.",
    "Probe execution directories, generation preflight directories and session/thread identifiers.",
    "Generated pipeline/demo runs, private evaluation/reference fixture trees, and raw provider/CLI logs; only named source fixture generators are included.",
    "Experiment 005 and any other unlisted experiment/development artifacts; historical document references do not imply inclusion.",
    "Any file not explicitly admitted by the source/public-evidence allowlist.",
]


class HandoffError(ValueError):
    """Unsafe, incomplete, or altered package."""


def safe_name(name: str) -> tuple[str, ...]:
    if not isinstance(name, str) or not name or "\\" in name or ":" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        raise HandoffError("Invalid archive path")
    path = PurePosixPath(name)
    parts = path.parts
    if not parts or path.is_absolute() or str(path) != name or any(p in {".", ".."} or (p.startswith(".") and name != ".gitignore") for p in parts):
        raise HandoffError(f"Unsafe archive path: {name}")
    return parts


def allowed(name: str) -> bool:
    """The same narrow policy governs both source discovery and ZIP verification."""
    p = safe_name(name)
    if len(p) == 1:
        return name in ROOT_FILES
    directory = "/".join(p[:-1])
    if directory in PIPELINE_DIR_FILES:
        return p[-1] in PIPELINE_DIR_FILES[directory]
    if directory == DEVELOPMENT_DIRECTORY:
        return p[-1] in DEVELOPMENT_FILES
    if len(p) == 2:
        return ((p[0] in {"scripts", "tests"} and p[1].endswith(".py"))
                or name == "configs/study.example.json"
                or name == "templates/RESEARCH_LOG.md"
                or name in {"proposal/main.tex", "proposal/main.bib"})
    if len(p) == 4 and p[:2] == ("data", "public") and CASE_RE.fullmatch(p[2]):
        return p[3] in PUBLIC_FILES or bool(PATCH_RE.fullmatch(p[3]))
    if p[0] != "experiments" or p[1] not in EXPERIMENTS:
        return False
    q = p[2:]
    if len(q) == 1:
        return q[0] in EXP_FILES
    if len(q) == 2 and q[0] in ARMS:
        return q[1] in ARM_FILES
    if len(q) == 3 and q[0] in ARMS and q[1] == "artifacts":
        return bool(TEST_RUN_RE.fullmatch(q[2]))
    if len(q) >= 3 and q[0] == "generation" and CASE_RE.fullmatch(q[1]):
        return ((len(q) == 3 and q[2] in GEN_CASE_FILES)
                or (len(q) == 4 and q[2] in ARMS and q[3] in ARM_FILES))
    if len(q) >= 3 and q[0] == "artifacts" and CASE_RE.fullmatch(q[1]):
        if len(q) == 3:
            return q[2] in CASE_FILES
        if len(q) == 4 and q[2] in {"available-tests-v1", "module-files-v2"}:
            return q[3] == "protocol.json" or bool(BASELINE_RE.fullmatch(q[3]))
        if len(q) == 4 and q[2] == "generated-tests":
            return q[3] == "protocol.json"
        if len(q) == 5 and q[2] == "generated-tests" and q[3] in ARMS:
            return q[4] in {"outcomes.json", "metrics.json"} or bool(TEST_RUN_RE.fullmatch(q[4]))
    return False


def _directory(path: Path) -> bool:
    if path.is_symlink():
        raise HandoffError(f"Symlink directory not permitted: {path.name}")
    return path.is_dir()


def collect_files(root: Path) -> dict[str, Path]:
    """Visit only explicitly named shallow directories; never walk the repository."""
    result: dict[str, Path] = {}

    def visit(directory: Path) -> None:
        if not _directory(directory):
            return
        for file in sorted(directory.iterdir()):
            if file.name.startswith(".") and file.relative_to(root).as_posix() != ".gitignore":
                continue
            relative = file.relative_to(root).as_posix()
            if allowed(relative):
                if file.is_symlink() or not file.is_file():
                    raise HandoffError(f"Expected regular file: {relative}")
                result[relative] = file

    visit(root)
    for name in ("scripts", "tests", "configs", "templates", "proposal"):
        visit(root / name)
    # Check each named ancestor so a symlinked parent cannot redirect a shallow
    # visit into an unrelated tree. No recursive source discovery is performed.
    for relative in sorted(set(PIPELINE_DIR_FILES) | {DEVELOPMENT_DIRECTORY}):
        directory = root
        for part in relative.split("/"):
            directory = directory / part
            if not _directory(directory):
                break
        else:
            visit(directory)
    public = root / "data" / "public"
    if _directory(root / "data") and _directory(public):
        for case in sorted(public.iterdir()):
            if CASE_RE.fullmatch(case.name):
                visit(case)
    exp_root = root / "experiments"
    if _directory(exp_root):
        for name in EXPERIMENTS:
            exp = exp_root / name
            if not _directory(exp):
                continue
            visit(exp)
            for arm in ARMS:
                visit(exp / arm)
                if _directory(exp / arm):
                    visit(exp / arm / "artifacts")
            generation = exp / "generation"
            if _directory(generation):
                for case in sorted(generation.iterdir()):
                    if CASE_RE.fullmatch(case.name):
                        visit(case)
                        if _directory(case):
                            for arm in ARMS:
                                visit(case / arm)
            artifacts = exp / "artifacts"
            if _directory(artifacts):
                for case in sorted(artifacts.iterdir()):
                    if CASE_RE.fullmatch(case.name):
                        visit(case)
                        if not _directory(case):
                            continue
                        for suite in ("available-tests-v1", "module-files-v2", "generated-tests"):
                            visit(case / suite)
                        if _directory(case / "generated-tests"):
                            for arm in ARMS:
                                visit(case / "generated-tests" / arm)
    missing = REQUIRED - result.keys()
    if missing:
        raise HandoffError("Missing required source files: " + ", ".join(sorted(missing)))
    return dict(sorted(result.items()))


def _json(data: bytes, name: str):
    def unique_pairs(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise HandoffError(f"Duplicate JSON key in {name}: {key}")
            out[key] = value
        return out
    try:
        return json.loads(data, object_pairs_hook=unique_pairs)
    except (ValueError, UnicodeError) as error:
        raise HandoffError(f"Invalid JSON in {name}: {error}") from error


def inspect_content(name: str, content: bytes) -> None:
    if not name.endswith(".json"):
        return
    value = _json(content, name)

    def check(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if re.sub(r"[^a-z]", "", key.lower()) in SENSITIVE_KEYS:
                    raise HandoffError(f"Sensitive identifier field in {name}: {key}")
                check(child)
        elif isinstance(item, list):
            for child in item:
                check(child)
    check(value)
    if name == "RUN_STATUS.json":
        if not isinstance(value, dict) or value.get("experiments_enabled") is not False or value.get("paid_runs_enabled") is not False:
            raise HandoffError("RUN_STATUS.json must explicitly disable experiments and paid runs")


def _manifest(files: list[dict]) -> dict:
    return {"format_version": 1, "policy": POLICY, "scope": SCOPE,
            "omissions": OMISSIONS, "files": files}


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = (stat.S_IFREG | 0o644) << 16
    return info


def build(root: Path, output: Path) -> dict:
    root = root.resolve()
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise HandoffError("Refusing to replace an existing output")
    if output.suffix.lower() != ".zip":
        raise HandoffError("Output must have a .zip suffix")
    files = collect_files(root)
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix="handoff-", suffix=".tmp", dir=output.parent)
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        records = []
        total = 0
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, path in files.items():
                # Recheck immediately before reading; frozen originals are never modified.
                if path.is_symlink() or path.stat().st_size > MAX_FILE_BYTES:
                    raise HandoffError(f"Unsafe or oversized input: {name}")
                content = path.read_bytes()
                total += len(content)
                if len(content) > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                    raise HandoffError("Package exceeds size limits")
                inspect_content(name, content)
                records.append({"path": name, "sha256": hashlib.sha256(content).hexdigest(), "size": len(content)})
                archive.writestr(_zip_info(name), content)
            content = (json.dumps(_manifest(records), indent=2, sort_keys=True) + "\n").encode()
            archive.writestr(_zip_info(MANIFEST), content)
        report = verify(temporary)
        # Atomic publication without overwriting an output created concurrently.
        os.link(temporary, output)
        return report
    finally:
        temporary.unlink(missing_ok=True)


def verify(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(infos) > MAX_MEMBERS or len(names) != len(set(names)):
                raise HandoffError("Too many or duplicate ZIP members")
            if sum(info.file_size for info in infos) > MAX_TOTAL_BYTES:
                raise HandoffError("Archive exceeds uncompressed size limit")
            for info in infos:
                safe_name(info.filename)
                mode = info.external_attr >> 16
                if info.is_dir() or stat.S_ISLNK(mode) or (stat.S_IFMT(mode) not in (0, stat.S_IFREG)) or info.flag_bits & 1:
                    raise HandoffError(f"Non-regular or encrypted member: {info.filename}")
                if info.file_size > MAX_FILE_BYTES:
                    raise HandoffError(f"Oversized member: {info.filename}")
                if info.filename != MANIFEST and not allowed(info.filename):
                    raise HandoffError(f"Unexpected member outside policy: {info.filename}")
            if MANIFEST not in names:
                raise HandoffError("Missing handoff manifest")
            manifest = _json(archive.read(MANIFEST), MANIFEST)
            if not isinstance(manifest, dict) or set(manifest) != set(_manifest([])):
                raise HandoffError("Invalid manifest structure")
            records = manifest.get("files")
            if not isinstance(records, list) or manifest != _manifest(records):
                raise HandoffError("Manifest policy/scope does not match this verifier")
            expected = {}
            for record in records:
                if not isinstance(record, dict) or set(record) != {"path", "sha256", "size"}:
                    raise HandoffError("Invalid manifest file record")
                name = record["path"]
                if not isinstance(name, str) or not allowed(name) or name in expected:
                    raise HandoffError("Invalid or duplicate manifest path")
                if type(record["size"]) is not int or not 0 <= record["size"] <= MAX_FILE_BYTES or not isinstance(record["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", record["sha256"]):
                    raise HandoffError("Invalid manifest size or SHA256")
                expected[name] = record
            if list(expected) != sorted(expected):
                raise HandoffError("Manifest paths are not sorted")
            if set(names) != set(expected) | {MANIFEST} or not REQUIRED <= expected.keys():
                raise HandoffError("Missing or unexpected files relative to manifest/required files")
            for name, record in expected.items():
                content = archive.read(name)
                if len(content) != record["size"] or hashlib.sha256(content).hexdigest() != record["sha256"]:
                    raise HandoffError(f"Size or SHA256 mismatch: {name}")
                inspect_content(name, content)
            return {"verified": True, "policy": POLICY, "file_count": len(expected),
                    "content_bytes": sum(record["size"] for record in expected.values()),
                    "experiments_enabled": False, "paid_runs_enabled": False}
    except (zipfile.BadZipFile, OSError, RuntimeError) as error:
        raise HandoffError(f"Cannot verify ZIP: {error}") from error


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("build", help="Create a new immutable handoff ZIP")
    create.add_argument("--output", type=Path, required=True)
    create.add_argument("--root", type=Path, default=ROOT, help="Project root (defaults to this script's project)")
    check = sub.add_parser("verify", help="Verify an archive without extracting or executing it")
    check.add_argument("archive", type=Path)
    args = parser.parse_args(argv)
    try:
        result = build(args.root, args.output) if args.command == "build" else verify(args.archive)
    except (HandoffError, OSError) as error:
        parser.exit(1, f"Handoff error: {error}\n")
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    if sys.version_info < (3, 11):
        raise SystemExit("Python 3.11 or later is required")
    raise SystemExit(main())
