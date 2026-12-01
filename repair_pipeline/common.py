"""Small shared integrity helpers; no model calls or experiment side effects."""
import hashlib
import json
from pathlib import Path


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def file_digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        handle.write(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n")


def tree_files(path):
    root = Path(path).resolve()
    if not root.is_dir():
        raise ValueError("Missing source tree: " + str(root))
    ignored = {".git", "__pycache__", ".venv"}
    result = {}
    for item in sorted(root.rglob("*")):
        relative = item.relative_to(root)
        if any(part in ignored for part in relative.parts) or item.suffix == ".pyc":
            continue
        if item.is_symlink():
            raise ValueError("Symlink in source tree: " + str(relative))
        if item.is_file():
            result[relative.as_posix()] = file_digest(item)
    return result


def tree_digest(path):
    return digest(tree_files(path))


def positive_int(value, name, maximum=None):
    if type(value) is not int or value < 1 or (maximum is not None and value > maximum):
        raise ValueError("Invalid positive integer " + name)
    return value
