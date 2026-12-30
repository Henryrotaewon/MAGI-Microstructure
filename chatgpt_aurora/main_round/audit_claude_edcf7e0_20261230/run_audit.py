"""Inject only empty strategy namespace; no participant strategies loaded."""
import sys,types,runpy
sys.modules['strategy']=types.ModuleType('strategy')
sys.modules["strategy"].params=lambda cfg:{"name":"audit_fixture"}
path=sys.argv[1];sys.argv=[path]+sys.argv[2:]
runpy.run_path(path,run_name='__main__')
