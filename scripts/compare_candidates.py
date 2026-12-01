"""Build a textual/AST map of supplied unified patches without changing files."""

import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import tokenize


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
METADATA = (
    "index ", "old mode ", "new mode ", "new file mode ",
    "deleted file mode ", "similarity index ", "dissimilarity index ",
    "rename from ", "rename to ", "copy from ", "copy to ",
)


def patch_path(value):
    """Normalize a diff header; never permit traversal or hidden file reads."""
    value = value.split("\t", 1)[0]
    if value.startswith('"'):
        try:
            value = ast.literal_eval(value)
        except (SyntaxError, ValueError) as error:
            raise ValueError("Invalid quoted diff path") from error
    if value == "/dev/null":
        return None
    if value.startswith(("a/", "b/")):
        value = value[2:]
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(
        part in (".", "..") or part.startswith(".") for part in value.split("/")
    ):
        raise ValueError("Unsafe or hidden diff path: " + value)
    return path.as_posix()


def parse_patch(text):
    """Parse ordinary git/unified text diffs and validate hunk line counts."""
    lines = text.splitlines()
    files = []
    current = None

    def finish():
        if current is None:
            return
        if current["old_header"] != current["new_header"]:
            raise ValueError("Incomplete ---/+++ file headers")
        if not current["hunks"] and not current["metadata"]:
            raise ValueError("File section has no hunks or metadata")
        if current["old_path"] is None and current["new_path"] is None:
            raise ValueError("Both diff paths are /dev/null")
        files.append(current)

    def section(old=None, new=None):
        return {"old_path": old, "new_path": new, "old_header": False,
                "new_header": False, "metadata": [], "hunks": []}

    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git "):
            finish()
            fields = shlex.split(line)
            if len(fields) != 4:
                raise ValueError("Invalid diff --git header")
            current = section(patch_path(fields[2]), patch_path(fields[3]))
            index += 1
        elif line.startswith("--- "):
            if current is not None and current["old_header"]:
                finish()
                current = None
            if current is None:
                current = section()
            current["old_path"] = patch_path(line[4:])
            current["old_header"] = True
            index += 1
        elif line.startswith("+++ "):
            if current is None or not current["old_header"] or current["new_header"]:
                raise ValueError("Unexpected +++ file header")
            current["new_path"] = patch_path(line[4:])
            current["new_header"] = True
            index += 1
        elif line.startswith("@@"):
            match = HUNK.fullmatch(line)
            if match is None or current is None or not current["new_header"]:
                raise ValueError("Invalid hunk header or missing file headers")
            old_start, old_count, new_start, new_count = (
                int(match[1]), int(match[2] or 1), int(match[3]), int(match[4] or 1)
            )
            hunk = {"old_start": old_start, "old_count": old_count,
                    "new_start": new_start, "new_count": new_count,
                    "section": match[5].strip(), "lines": []}
            old_seen = new_seen = 0
            index += 1
            while old_seen < old_count or new_seen < new_count:
                if index >= len(lines):
                    raise ValueError("Truncated hunk")
                body = lines[index]
                index += 1
                if body == "\\ No newline at end of file":
                    continue
                if not body or body[0] not in " +-":
                    raise ValueError("Invalid or truncated hunk body")
                prefix = body[0]
                hunk["lines"].append({"kind": prefix, "text": body[1:],
                                      "old_line": old_start + old_seen if prefix != "+" else None,
                                      "new_line": new_start + new_seen if prefix != "-" else None})
                old_seen += prefix != "+"
                new_seen += prefix != "-"
                if old_seen > old_count or new_seen > new_count:
                    raise ValueError("Hunk line count exceeds header")
            current["hunks"].append(hunk)
        elif line == "\\ No newline at end of file":
            if current is None or not current["hunks"]:
                raise ValueError("Unexpected newline marker")
            index += 1
        elif line.startswith(METADATA):
            if current is None:
                raise ValueError("Metadata before a diff header")
            current["metadata"].append(line)
            if line.startswith("new file mode "):
                current["old_path"] = None
            elif line.startswith("deleted file mode "):
                current["new_path"] = None
            index += 1
        elif not line:
            index += 1
        else:
            raise ValueError("Unsupported or malformed patch line: " + line[:100])
    finish()
    if not files:
        raise ValueError("Patch contains no file sections")
    keys = [item["new_path"] or item["old_path"] for item in files]
    if len(keys) != len(set(keys)):
        raise ValueError("Repeated file sections are unsupported")
    return files


def reconstruct(base_text, file_diff):
    """Verify context and reconstruct candidate text in memory for AST parsing."""
    base = base_text.splitlines()
    result = []
    cursor = 0
    for hunk in file_diff["hunks"]:
        position = hunk["old_start"] - 1 if hunk["old_count"] else hunk["old_start"]
        if not cursor <= position <= len(base):
            raise ValueError("Hunk location overlaps or exceeds base file")
        result.extend(base[cursor:position])
        new_position = hunk["new_start"] - 1 if hunk["new_count"] else hunk["new_start"]
        if len(result) != new_position:
            raise ValueError("Hunk new-line position disagrees with reconstruction")
        for line in hunk["lines"]:
            if line["kind"] != "+":
                if position >= len(base) or base[position] != line["text"]:
                    raise ValueError("Hunk context/deletion does not match supplied base")
                position += 1
            if line["kind"] != "-":
                result.append(line["text"])
        cursor = position
    result.extend(base[cursor:])
    if file_diff["new_path"] is None and result:
        raise ValueError("Deleted-file patch leaves content")
    return "\n".join(result) + ("\n" if result else "")


def touched_symbols(source, path, changed_lines):
    if path is None or not path.endswith(".py"):
        return [], None
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as error:
        return [], {"type": "SyntaxError", "line": error.lineno, "message": error.msg}
    symbols = []

    def visit(node, parents):
        named = isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        context = parents
        if named:
            context = parents + [node.name]
            start = min([node.lineno] + [item.lineno for item in node.decorator_list])
            end = node.end_lineno
            if any(start <= line <= end for line in changed_lines):
                symbols.append({"name": ".".join(context),
                                "kind": "class" if isinstance(node, ast.ClassDef) else "function",
                                "start_line": start, "end_line": end})
        for child in ast.iter_child_nodes(node):
            visit(child, context)

    visit(tree, [])
    return sorted(symbols, key=lambda item: (item["start_line"], item["name"])), None


def read_base(base_dir, relative):
    if relative is None:
        return ""
    target = (base_dir / relative).resolve()
    try:
        resolved_relative = target.relative_to(base_dir)
    except ValueError as error:
        raise ValueError("Base path escapes --base") from error
    if any(part.startswith(".") for part in resolved_relative.parts):
        raise ValueError("Base path resolves to a hidden file")
    if relative.endswith(".py"):
        with tokenize.open(target) as handle:
            return handle.read()
    return target.read_text(encoding="utf-8")


def compare_candidates(base_dir, patch_paths):
    base_dir = Path(base_dir).resolve()
    if not base_dir.is_dir():
        raise ValueError("--base must be an existing directory")
    candidates = []
    by_file = {}
    for number, patch in enumerate(patch_paths, 1):
        patch = Path(patch).resolve()
        candidate_id = "candidate_{:03d}".format(number)
        contents = patch.read_bytes()
        candidates.append({"candidate_id": candidate_id, "patch_path": str(patch),
                           "patch_sha256": hashlib.sha256(contents).hexdigest()})
        for file_diff in parse_patch(contents.decode("utf-8")):
            old_path, new_path = file_diff["old_path"], file_diff["new_path"]
            path = new_path or old_path
            base_text = read_base(base_dir, old_path)
            candidate_text = reconstruct(base_text, file_diff)
            additions = [{"line": line["new_line"], "text": line["text"]}
                         for hunk in file_diff["hunks"] for line in hunk["lines"]
                         if line["kind"] == "+"]
            deletions = [{"line": line["old_line"], "text": line["text"]}
                         for hunk in file_diff["hunks"] for line in hunk["lines"]
                         if line["kind"] == "-"]
            base_symbols, base_error = touched_symbols(base_text, old_path, {x["line"] for x in deletions})
            candidate_symbols, candidate_error = touched_symbols(candidate_text, new_path, {x["line"] for x in additions})
            status = ("added" if old_path is None else "deleted" if new_path is None
                      else "renamed" if old_path != new_path else "modified")
            by_file.setdefault(path, {})[candidate_id] = {
                "candidate_id": candidate_id, "status": status,
                "old_path": old_path, "new_path": new_path,
                "additions": additions, "deletions": deletions,
                "changed_symbols": {"base": base_symbols, "candidate": candidate_symbols},
                "ast_errors": {"base": base_error, "candidate": candidate_error},
                "metadata": file_diff["metadata"], "hunks": file_diff["hunks"],
            }
    if not candidates:
        raise ValueError("Supply at least one --patch")
    return {
        "schema_version": 1, "base_dir": str(base_dir),
        "interpretation": "Textual hunks and AST spans only; no semantic equivalence, correctness, or execution claims.",
        "candidates": candidates,
        "files": [{"path": path, "candidate_columns": [
            by_file[path].get(candidate["candidate_id"], {
                "candidate_id": candidate["candidate_id"], "status": "unchanged",
                "additions": [], "deletions": [],
                "changed_symbols": {"base": [], "candidate": []},
            }) for candidate in candidates]} for path in sorted(by_file)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--patch", required=True, action="append", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = compare_candidates(args.base, args.patch)
    except (ValueError, OSError, UnicodeError, LookupError) as error:
        parser.exit(2, "compare_candidates: " + str(error) + "\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
