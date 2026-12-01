"""Conservative base-anchored, lexical patch inventory (no semantic claims)."""

import ast
import hashlib
from pathlib import Path
import tokenize


def read_source(root, path):
    if path is None:
        return ""
    target = Path(root) / path
    if path.endswith(".py"):
        with tokenize.open(target) as handle:
            return handle.read()
    return target.read_text(encoding="utf-8")


def functions(source, path):
    if not path.endswith(".py"):
        return [], "non_python_module"
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError:
        return [], "unparseable_python"
    found = []

    def visit(node, names):
        named = isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        scope = names + [node.name] if named else names
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append({"qualified_name": ".".join(scope),
                          "start": min([node.lineno] + [x.lineno for x in node.decorator_list]),
                          "end": node.end_lineno})
        for child in ast.iter_child_nodes(node):
            visit(child, scope)

    visit(tree, [])
    return found, None


def _owner(symbols, line):
    hits = [item for item in symbols if item["start"] <= line <= item["end"]]
    return min(hits, key=lambda x: x["end"] - x["start"]) if hits else None


def _hunk_owner(hunk, symbols, source, path_error):
    """A changed block must have one unambiguous original-function anchor."""
    owners, reason = [], path_error
    block, cursor = [], hunk["old_start"]

    def flush():
        if not block:
            return
        deleted = [x["old_line"] for x in block if x["kind"] == "-"]
        if deleted:
            anchors = deleted
        else:
            # At a function boundary, do not guess which side owns an insertion.
            anchors = [cursor - 1, cursor]
        local = [_owner(symbols, line) for line in anchors]
        owners.extend(local)
        block.clear()

    for line in hunk["lines"]:
        if line["kind"] == " ":
            flush()
        else:
            block.append(line)
        if line["kind"] != "+":
            cursor += 1
    flush()
    identities = {(x["qualified_name"], x["start"], x["end"]) if x else None for x in owners}
    if len(identities) == 1 and None not in identities:
        return next(x for x in owners if x), reason
    if len(identities) > 1:
        reason = reason or "hunk_changes_multiple_or_ambiguous_base_units"
    elif not source:
        reason = reason or "no_original_file_anchor"
    return {"qualified_name": "<module>", "start": 1 if source else 0,
            "end": len(source.splitlines())}, reason


def _slice(source, start, end):
    return "\n".join(source.splitlines()[max(start - 1, 0):end]) + ("\n" if end else "")


def build_inventory(base, candidates, parsed):
    """Assign each raw hunk once, keeping unresolved mapping evidence explicit."""
    units, by_path, source_cache = {}, {}, {}
    count = 0
    unresolved_hunks = []
    for candidate in candidates:
        cid = candidate["candidate_id"]
        by_path[cid] = {}
        for file_diff in parsed[cid]:
            old_path, new_path = file_diff["old_path"], file_diff["new_path"]
            path = old_path or new_path
            source = read_source(base, old_path)
            source_cache[path] = source
            symbols, error = functions(source, path)
            variant = read_source(candidate["checkout"], new_path) if new_path else ""
            variant_symbols, _ = functions(variant, new_path or path)
            original_names = {item["qualified_name"] for item in symbols}
            variant_names = {item["qualified_name"] for item in variant_symbols}
            added_symbols = [item for item in variant_symbols if item["qualified_name"] not in original_names]
            by_path[cid][path] = file_diff
            for index, hunk in enumerate(file_diff["hunks"]):
                count += 1
                symbol, reason = _hunk_owner(hunk, symbols, source, error)
                additions = [line["new_line"] for line in hunk["lines"] if line["kind"] == "+"]
                touches_added_function = any(item["start"] <= line <= item["end"]
                                             for item in added_symbols for line in additions)
                if symbol["qualified_name"] != "<module>" and symbol["qualified_name"] not in variant_names:
                    reason = reason or "function_deleted_or_renamed"
                elif touches_added_function:
                    # Mixed edits and a newly inserted function cannot all be
                    # represented as an alternative of an existing function.
                    reason = reason or "added_function_without_base_anchor"
                    symbol = {"qualified_name": "<module>", "start": 1 if source else 0,
                              "end": len(source.splitlines())}
                if old_path != new_path:
                    reason = reason or ("added_file" if old_path is None else
                                        "deleted_file" if new_path is None else "renamed_file")
                key = (path, symbol["qualified_name"], symbol["start"], symbol["end"])
                if key not in units:
                    uid = "unit_" + hashlib.sha256(repr(key).encode()).hexdigest()[:20]
                    units[key] = {"unit_id": uid, "path": path, **symbol,
                                  "base": {"source": _slice(source, symbol["start"], symbol["end"]),
                                           "start": symbol["start"], "end": symbol["end"],
                                           "witness_lines": []},
                                  "alternatives": {}, "mapping_status": "mapped", "unresolved": []}
                unit = units[key]
                raw = {**hunk, "hunk_id": cid + ":" + path + ":" + str(index),
                       "old_path": old_path, "new_path": new_path,
                       "metadata": file_diff["metadata"],
                       "raw": "@@ -{},{} +{},{} @@{}\n{}".format(
                           hunk["old_start"], hunk["old_count"], hunk["new_start"],
                           hunk["new_count"], (" " + hunk["section"]) if hunk["section"] else "",
                           "\n".join(x["kind"] + x["text"] for x in hunk["lines"]))}
                alt = unit["alternatives"].setdefault(cid, {"hunks": [], "unresolved": []})
                alt["hunks"].append(raw)
                if reason:
                    record = {"candidate_id": cid, "hunk_id": raw["hunk_id"], "reason": reason}
                    unit["unresolved"].append(record)
                    alt["unresolved"].append(reason)
                    unit["mapping_status"] = "unresolved"
                    unresolved_hunks.append(record)

    ordered = []
    for key, unit in sorted(units.items()):
        path, name, _, _ = key
        source = source_cache[path]
        original_symbols, _ = functions(source, path)
        for candidate in candidates:
            cid = candidate["candidate_id"]
            alt = unit["alternatives"].setdefault(cid, {"hunks": [], "unresolved": []})
            diff = by_path[cid].get(path)
            candidate_path = diff["new_path"] if diff else path
            # A module added by one repair need not exist in another repair.
            if candidate_path and not (Path(candidate["checkout"]) / candidate_path).exists():
                candidate_path = None
            variant = read_source(candidate["checkout"], candidate_path) if candidate_path else ""
            symbols, error = functions(variant, candidate_path or path)
            match = None
            if name == "<module>":
                match = {"start": 1 if variant else 0, "end": len(variant.splitlines())}
            elif diff and diff["old_path"] != diff["new_path"]:
                alt["unresolved"].append("file_identity_changed")
            else:
                originals = [x for x in original_symbols if x["qualified_name"] == name]
                matches = [x for x in symbols if x["qualified_name"] == name]
                if len(originals) == len(matches) == 1:
                    match = matches[0]
                else:
                    alt["unresolved"].append("function_deleted_renamed_or_ambiguous")
            if error:
                alt["unresolved"].append(error)
            changed = sorted({line["new_line"] for hunk in alt["hunks"]
                              for line in hunk["lines"] if line["kind"] == "+"})
            removed = sorted({line["old_line"] for hunk in alt["hunks"]
                              for line in hunk["lines"] if line["kind"] == "-"})
            witness = [line for line in changed if match and match["start"] <= line <= match["end"]]
            alt.update({"path": candidate_path,
                        "source": _slice(variant, match["start"], match["end"]) if match else None,
                        "start": match["start"] if match else None,
                        "end": match["end"] if match else None,
                        "changed_lines": changed, "removed_base_lines": removed,
                        "witness_lines": witness, "mapping_status": "unresolved" if alt["unresolved"] else "mapped"})
            if alt["unresolved"]:
                unit["mapping_status"] = "unresolved"
            unit["base"]["witness_lines"] = sorted(set(unit["base"]["witness_lines"]) | set(removed))
        ordered.append(unit)
    return ordered, {"total_hunks": count,
                     "assigned_hunks": sum(len(a["hunks"]) for u in ordered for a in u["alternatives"].values()),
                     "unresolved_hunks": unresolved_hunks}


def lexical_tokens(base, file_diffs):
    tokens = set()
    for diff in file_diffs:
        path = diff["old_path"] or diff["new_path"]
        tokens.add("file:" + path)
        source = read_source(base, diff["old_path"])
        symbols, error = functions(source, path)
        for hunk in diff["hunks"]:
            owner, _ = _hunk_owner(hunk, symbols, source, error)
            tokens.add("base-unit:" + path + ":" + owner["qualified_name"])
    return tokens
