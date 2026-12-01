import copy
import tempfile
from pathlib import Path
import unittest

from repair_comparison.runner import final_gate, run
from repair_pipeline.common import write_json


class LaunchGateTests(unittest.TestCase):
    def test_final_missing_cost_and_tokens_refused(self):
        p={'cohort':'final','budgets':{'max_total_tokens':250000}}
        reasons=final_gate(p,{'cases':[{}]})
        self.assertTrue(any('max_cost_usd' in r for r in reasons))
        self.assertTrue(any('max_total_tokens' in r for r in reasons))
        self.assertTrue(any('independent_controls_valid' in r for r in reasons))

    def test_development_is_not_held_out(self):
        self.assertEqual(final_gate({'cohort':'development'},{}),[])

    def test_batch_launch_refuses_uncapped_model_work_before_creating_output(self):
        from repair_comparison.engine import validate_budgets
        p={'cohort':'development','conditions':['B0','B1','B2','P'],'repetitions':1,
           'budgets':{'max_calls':8,'max_rounds':3,'max_tests':3,'max_properties':3,'max_processes':60,
             'process_timeout_seconds':30,'run_timeout_seconds':1800,'final_repeats':2,'max_total_tokens':250000,
             'max_input_tokens':220000,'max_output_tokens':30000,'max_reasoning_tokens':30000,
             'max_context_bytes':320000,'max_output_bytes':65536}}
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);write_json(root/'protocol.json',p)
            write_json(root/'study.json',{'protocol':str(root/'protocol.json'),'cases':[{'path':'not-read'}]})
            with self.assertRaisesRegex(ValueError,'configured max_generation_runs'):
                run(root/'study.json',root/'output')
            self.assertFalse((root/'output').exists())


if __name__=='__main__':unittest.main()
