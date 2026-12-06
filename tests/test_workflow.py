import hashlib
import json
from pathlib import Path
from dataclasses import replace
import pytest
from app.agent import run_agent, DemoPlanner
from app.config import Settings
from app.domain import DomainError
from app.store import Store
from experiments.hw3.evaluation import FaultStore, setup, evaluate


@pytest.fixture
def store(tmp_path): return Store(tmp_path/'kitchen.sqlite3')


class Sequence:
    def __init__(self,*messages): self.messages=iter(messages)
    def next(self,messages): return next(self.messages)


def call(name,args): return DemoPlanner.call(name,args)


def test_submitted_baseline_is_exact():
    path=Path(__file__).resolve().parents[1]/'app/baseline_hw2.py'
    assert hashlib.sha256(path.read_bytes()).hexdigest()=='9b0fec18c01dc7371a1d67cc77fec7872a32653d89363489567f55aa51ed3b0f'


def test_baseline_and_after_same_prompt_and_simple_result(store,tmp_path):
    from app.agent import SYSTEM_PROMPT
    from app.baseline_hw2 import SYSTEM_PROMPT as ORIGINAL
    assert SYSTEM_PROMPT==ORIGINAL
    before=run_agent(store,Settings(mode='demo',agent_version='before'),'安排下一批工作')
    after=run_agent(Store(tmp_path/'after.sqlite3'),Settings(mode='demo'),'安排下一批工作')
    assert before['proposals'][0]['assignments']==after['proposals'][0]['assignments']
    assert before['llm_calls']==after['llm_calls']==3
    assert before['recovery_count']==after['recovery_count']==0
    assert store.traces(before['id'])['agent_version']=='before'


def test_missing_read_is_blocked_then_recovered(store):
    planner=Sequence(call('propose_schedule',{'state_version':1}),{'content':'提案待確認'})
    trace=run_agent(store,Settings(mode='ollama'),'安排工作',planner)
    assert trace['status']=='completed' and trace['outcome']=='recovered'
    assert trace['recovery_count']==1 and trace['tool_calls']==3 and trace['tool_executions']==2
    assert trace['steps'][1]['executed'] is False
    assert trace['steps'][2]['result']['error']['code']=='STATE_REQUIRED'
    assert trace['proposals'] and store.snapshot()['version']==1


def test_wrong_observed_version_is_not_executed(store):
    planner=Sequence(call('get_kitchen_state',{}),call('propose_schedule',{'state_version':42}),{'content':'提案待確認'})
    trace=run_agent(store,Settings(mode='ollama'),'安排工作',planner)
    errors=[s['result'].get('error',{}).get('code') for s in trace['steps'] if s['type']=='observation']
    assert 'OBSERVED_VERSION_MISMATCH' in errors
    assert trace['status']=='completed' and trace['proposals'][0]['state_version']==1


def test_stale_once_recovers_with_real_events(store):
    store=FaultStore(store,'stale_once')
    trace=run_agent(store,Settings(mode='demo'),'安排下一批工作')
    assert trace['status']=='completed' and trace['outcome']=='recovered'
    assert trace['recovery_count']==1 and trace['tool_calls']==4 and trace['llm_calls']==3
    assert [a['order_id'] for a in trace['proposals'][0]['assignments']]==['O002']
    assert evaluate({'expected':'recovered_proposal','scenario':'stale_once'},trace,store)['passed']
    assert [s['name'] for s in trace['steps'] if s['type']=='tool_call' and s['origin']=='recovery']==['get_kitchen_state','propose_schedule']


def test_continuous_changes_stop_within_both_limits(store):
    trace=run_agent(FaultStore(store,'stale_always'),Settings(mode='demo'),'安排下一批工作')
    assert trace['error']['code']=='RECOVERY_LIMIT'
    assert trace['tool_calls']==6 and trace['recovery_count']==2 and not trace['proposals']


def test_small_tool_budget_never_overruns(store):
    trace=run_agent(FaultStore(store,'stale_once'),Settings(mode='demo',max_calls=3),'安排下一批工作')
    assert trace['error']['code']=='TOOL_LIMIT'
    assert trace['tool_calls']==2 and trace['recovery_count']==0


@pytest.mark.parametrize('scenario,code',[('all_offline','NO_FEASIBLE_TASK'),('resources_reserved','NO_FEASIBLE_TASK')])
def test_business_error_is_not_retried(store,scenario,code):
    setup(store,scenario)
    trace=run_agent(store,Settings(mode='demo'),'安排下一批工作')
    assert trace['status']=='tool_error' and trace['recovery_count']==0
    assert trace['tool_calls']==2 and trace['answer_source']=='tool_error_guard'
    assert trace['steps'][-2]['result']['error']['code']==code


def test_unknown_order_does_not_trigger_an_unrelated_query(store):
    planner=Sequence(call('get_order_risks',{'order_id':'O999'}),call('get_kitchen_state',{}))
    trace=run_agent(store,Settings(mode='ollama'),'查詢O999',planner)
    assert trace['tool_calls']==1 and trace['status']=='tool_error'
    assert '找不到' in trace['answer']
    assert trace['steps'][-2]['type']=='blocked_followup'
    assert trace['steps'][-2]['requested_tools']==['get_kitchen_state']


def test_invalid_arguments_not_silently_coerced(store):
    planner=Sequence(call('propose_schedule',{'state_version':'1','strategy':'FIFO'}),{'content':'請核對參數'})
    trace=run_agent(store,Settings(mode='ollama'),'排程',planner)
    assert trace['status']=='tool_error' and trace['recovery_count']==0 and not trace['proposals']
    assert trace['steps'][2]['result']['error']['code']=='INVALID_ARGUMENTS'


def test_changes_during_model_final_answer_are_checked(store):
    class LateChange(DemoPlanner):
        def __init__(self): self.changed=False
        def next(self,messages):
            response=super().next(messages)
            if messages[-1]['role']=='tool' and messages[-1]['tool_name']=='propose_schedule' and not self.changed:
                store.event('late','station_offline','wok-1');self.changed=True
            return response
    trace=run_agent(store,Settings(mode='demo'),'安排下一批工作',LateChange())
    assert trace['status']=='completed' and trace['outcome']=='recovered'
    assert trace['proposals'][0]['state_version']==store.snapshot()['version']
    assert len(trace['proposals'][0]['assignments'])==1


def test_evaluator_does_not_accept_completed_without_proposal(store):
    wrapped=FaultStore(store,'initial')
    trace={'status':'completed','tool_calls':0,'proposals':[], 'steps':[],'answer':'已安排'}
    result=evaluate({'expected':'proposal','scenario':'initial'},trace,wrapped)
    assert not result['passed'] and not result['checks']['valid_proposal']


def test_setup_and_faults_are_identical_for_versions(tmp_path):
    states=[]
    for version in ('before','after'):
        wrapped=FaultStore(Store(tmp_path/f'{version}.sqlite3'),'stale_once')
        with pytest.raises(DomainError) as error:wrapped.propose(1)
        assert error.value.code=='STALE_STATE'
        states.append((wrapped.snapshot(),wrapped.injections))
    assert states[0]==states[1]
