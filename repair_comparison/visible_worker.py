"""Selection-visible tests only. Standalone Python 3.9-compatible receipt adapter."""
import importlib.util
import inspect
import json
from pathlib import Path
import sys
import traceback


def main():
    config=json.loads(Path(sys.argv[1]).read_text())
    sys.path.insert(0,str(Path.cwd()))
    receipt={'evaluation_status':'unknown','tests_executed':0,'failures':0,'errors':0,'skipped':0,'nodes':[]}
    if config['mode']=='pytest':
        import pytest
        class Plugin:
            def pytest_collection_finish(self,session):
                receipt['nodes']=[i.nodeid for i in session.items]
            def pytest_runtest_logreport(self,report):
                if report.when=='call':
                    receipt['tests_executed']+=1
                    receipt['failures']+=int(report.failed)
                elif report.failed: receipt['errors']+=1
                if report.skipped: receipt['skipped']+=1
        code=pytest.main(['-q','-p','no:cacheprovider',*config['nodes']],plugins=[Plugin()])
        if code not in (0,1): receipt['errors']+=1
    else:
        for name in config['nodes']:
            path,function=name.split('::')
            try:
                spec=importlib.util.spec_from_file_location('visible_test_module',str(Path.cwd()/path))
                module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
                fn=getattr(module,function)
                if inspect.signature(fn).parameters: raise ValueError('Test requires unsupported fixtures')
                receipt['tests_executed']+=1; receipt['nodes'].append(name); fn()
            except AssertionError:
                receipt['failures']+=1; traceback.print_exc()
            except Exception:
                receipt['errors']+=1; traceback.print_exc()
    if receipt['tests_executed'] and not receipt['errors'] and not receipt['skipped']:
        receipt['evaluation_status']='fail' if receipt['failures'] else 'pass'
    print('COMPARISON_VISIBLE_RECEIPT='+json.dumps(receipt))


if __name__=='__main__': main()
