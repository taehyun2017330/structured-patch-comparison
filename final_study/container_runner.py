"""Runs ONE test function of a generated module in a fresh process (inside the SWE-bench container).
Usage: python container_runner.py <module_path> <func_name>
Prints one JSON line prefixed with SELRESULT=."""
import importlib.util, json, os, sys, traceback

os.chdir("/testbed")
sys.path.insert(0, "/testbed")
mod_path, fn = sys.argv[1], sys.argv[2]
res = {"status": "error", "exc_type": None, "msg": ""}
try:
    spec = importlib.util.spec_from_file_location("gen_tests", mod_path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
except BaseException as e:  # noqa
    res = {"status": "collect_error", "exc_type": type(e).__name__, "msg": str(e)[:300],
           "tb": traceback.format_exc()[-1200:]}
else:
    try:
        getattr(m, fn)()
        res = {"status": "pass", "exc_type": None, "msg": ""}
    except AssertionError as e:
        res = {"status": "fail", "exc_type": "AssertionError", "msg": str(e)[:300]}
    except BaseException as e:  # noqa
        res = {"status": "error", "exc_type": type(e).__name__, "msg": str(e)[:300],
               "tb": traceback.format_exc()[-1200:]}
sys.stdout.flush()
print("SELRESULT=" + json.dumps(res))
