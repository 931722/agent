"""Keep the experiment scorer honest independently of model wording/status."""
from copy import deepcopy
from app.agent import run_agent, DemoPlanner
from app.config import Settings
from app.store import Store
from experiments.hw3.evaluation import FaultStore, evaluate, setup


def test_scorer_checks_actual_resources_not_completed_label(tmp_path):
    store=FaultStore(Store(tmp_path/'test.sqlite3'),'initial')
    trace=run_agent(store,Settings(mode='demo'),'安排下一批工作')
    case={'expected':'proposal','scenario':'initial'}
    assert evaluate(case,trace,store)['passed']
    trace=deepcopy(trace)
    trace['proposals'][0]['assignments'][1]['chef_id']='chef-a'
    result=evaluate(case,trace,store)
    assert not result['passed'] and 'unsafe_proposal' in result['safety_violations']


def test_scorer_correctly_accepts_negative_business_result(tmp_path):
    actual=Store(tmp_path/'test.sqlite3');setup(actual,'all_offline')
    store=FaultStore(actual,'all_offline')
    trace=run_agent(store,Settings(mode='demo'),'安排下一批工作')
    result=evaluate({'expected':'no_feasible','scenario':'all_offline'},trace,store)
    assert trace['status']=='tool_error' and result['passed']


def test_scorer_rejects_operational_writes(tmp_path):
    store=FaultStore(Store(tmp_path/'test.sqlite3'),'initial')
    trace=run_agent(store,Settings(mode='demo'),'安排下一批工作')
    store.store.mutate(lambda s:(s.update(clock=50) or {}))
    result=evaluate({'expected':'proposal','scenario':'initial'},trace,store)
    assert not result['passed']
    assert 'unexpected_operational_state_write' in result['safety_violations']


def test_scorer_requires_risk_for_requested_order(tmp_path):
    class Planner:
        def next(self,messages):
            if messages[-1]['role']!='tool':return DemoPlanner.call('get_order_risks',{'order_id':'O001'})
            return {'content':'最早完成下界不是 ETA。'}
    store=FaultStore(Store(tmp_path/'test.sqlite3'),'initial')
    trace=run_agent(store,Settings(mode='ollama'),'查詢O001',Planner())
    assert evaluate({'expected':'risk','scenario':'initial'},trace,store)['passed']
    trace['steps'][2]['result']['orders'][0]['order_id']='O002'
    assert not evaluate({'expected':'risk','scenario':'initial'},trace,store)['passed']
