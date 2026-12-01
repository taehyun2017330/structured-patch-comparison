import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.compare_candidates import compare_candidates


class CompareCandidatesTests(unittest.TestCase):
    def test_changed_method_and_side_by_side_candidate_columns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            base = root / "base"
            base.mkdir()
            (base / "module.py").write_text("class Box:\n    def value(self):\n        return 1\n")
            paths = []
            for number, value in enumerate((2, 3)):
                patch = root / (str(number) + ".patch")
                patch.write_text("diff --git a/module.py b/module.py\n--- a/module.py\n+++ b/module.py\n"
                                 "@@ -1,3 +1,3 @@\n class Box:\n     def value(self):\n"
                                 "-        return 1\n+        return " + str(value) + "\n")
                paths.append(patch)
            result = compare_candidates(base, paths)
            columns = result["files"][0]["candidate_columns"]
            self.assertEqual([column["additions"][0]["text"] for column in columns],
                             ["        return 2", "        return 3"])
            self.assertEqual([symbol["name"] for symbol in columns[0]["changed_symbols"]["base"]],
                             ["Box", "Box.value"])
            self.assertEqual(result, compare_candidates(base, paths))
            self.assertEqual((base / "module.py").read_text(),
                             "class Box:\n    def value(self):\n        return 1\n")

    def test_new_file_symbols_and_cli_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            patch = root / "new.patch"
            patch.write_text("diff --git a/new.py b/new.py\nnew file mode 100644\n"
                             "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1,2 @@\n"
                             "+def added():\n+    return 7\n")
            output = root / "map.json"
            script = Path(__file__).resolve().parents[1] / "scripts" / "compare_candidates.py"
            subprocess.run([sys.executable, str(script), "--base", str(root), "--patch", str(patch),
                            "--output", str(output)], check=True)
            column = json.loads(output.read_text())["files"][0]["candidate_columns"][0]
            self.assertEqual(column["status"], "added")
            self.assertEqual(column["changed_symbols"]["candidate"][0]["name"], "added")
            self.assertIsNone(column["ast_errors"]["candidate"])
            self.assertFalse((root / "new.py").exists())

    def test_malformed_context_traversal_and_syntax_are_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "x.py").write_text("def x():\n    return 1\n")
            patch = root / "candidate.patch"
            header = "--- a/x.py\n+++ b/x.py\n"
            for text in (header + "@@ -1,2 +1,2 @@\n def x():\n-    return 1\n",
                         header + "@@ -1,2 +1,2 @@\n def x():\n-    return 9\n+    return 2\n",
                         "--- a/../secret.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n",
                         "--- a/.hidden.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n"):
                patch.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    compare_candidates(root, [patch])
            patch.write_text(header + "@@ -1,2 +1,2 @@\n def x():\n-    return 1\n+    return (\n")
            column = compare_candidates(root, [patch])["files"][0]["candidate_columns"][0]
            self.assertEqual(column["ast_errors"]["candidate"]["type"], "SyntaxError")
            self.assertEqual(column["changed_symbols"]["candidate"], [])


if __name__ == "__main__":
    unittest.main()
