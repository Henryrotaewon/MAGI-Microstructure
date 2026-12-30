"""Original six unaffected execution fixtures (forced liquidation tested separately)."""
import sys,types,unittest
sys.modules['strategy']=types.ModuleType('strategy')
import audit_execution as t
suite=unittest.TestSuite()
for cls,methods in [(t.Audit,['test_freshness','test_post_signal','test_size_conversion_and_reuse','test_stop_partial_actual_book']),(t.ExecutionPath,['test_real_bot_work_freshness','test_real_bot_exit_partial'])]:
 for m in methods:suite.addTest(cls(m))
res=unittest.TextTestRunner(verbosity=2,stream=sys.stdout).run(suite)
sys.exit(not res.wasSuccessful())
