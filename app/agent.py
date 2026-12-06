"""Homework three: observable workflow checks and bounded stale-state recovery.

baseline_hw2.py is byte-for-byte the submitted agent at d0b5499.
The model prompt, schemas, planner and FIFO remain shared and unchanged.
"""
import json
from time import monotonic
from uuid import uuid4
import httpx  # Public import retained for the existing HTTP transport tests.
from .baseline_hw2 import SYSTEM_PROMPT, OllamaPlanner, DemoPlanner, public_content
from .baseline_hw2 import run_agent as run_baseline
from .domain import DomainError, utc_now
from .tools import ToolRegistry, ARG_MODELS
from pydantic import ValidationError


class CountedPlanner:
    def __init__(self, planner):
        self.planner, self.calls = planner, 0

    def next(self, messages):
        self.calls += 1
        return self.planner.next(messages)


class TraceStore:
    """Add measurements at persistence time without modifying baseline behavior."""
    def __init__(self, store, planner):
        self.store, self.planner = store, planner

    def __getattr__(self, name):
        return getattr(self.store, name)

    def save_trace(self, trace):
        trace.update(agent_version='before', llm_calls=self.planner.calls,
                     recovery_count=0, tool_executions=trace['tool_calls'])
        self.store.save_trace(trace)


class Workflow:
    def __init__(self, store, settings, trace):
        self.store, self.settings, self.trace = store, settings, trace
        self.registry = ToolRegistry(store)
        self.snapshot = None
        self.calls = self.executions = self.recoveries = 0
        self.last_result = None

    def record(self, name, args, origin, rejection=None):
        if self.calls >= self.settings.max_calls:
            raise DomainError('TOOL_LIMIT', '已達工具呼叫上限，停止本次流程；既有提案尚未確認。')
        self.calls += 1
        self.trace['steps'].append({'type':'decision', 'origin':origin,
            'content':f'{"模型選擇" if origin == "model" else "程式恢復呼叫"} {name}，驗證名稱、參數與流程。'})
        self.trace['steps'].append({'type':'tool_call','origin':origin,'name':name,
                                   'arguments':args,'executed':rejection is None})
        if rejection is None:
            self.executions += 1
            result = self.registry.call(name, args)
        else:
            result = {'ok':False, 'error':rejection}
        self.trace['steps'].append({'type':'observation','origin':origin,'name':name,'result':result})
        self.last_result = result
        if name == 'get_kitchen_state' and result.get('ok'):
            self.snapshot = result
        if name == 'propose_schedule':
            # Only the latest proposal is actionable in this request.
            self.trace['proposals'] = [result] if result.get('ok') else []
        return result

    def call(self, name, args):
        rejection = None
        if name == 'propose_schedule':
            try:
                parsed = ARG_MODELS[name].model_validate(args)
                if self.snapshot is None:
                    rejection = {'code':'STATE_REQUIRED','message':'本次尚未成功查詢廚房狀態，禁止直接產生提案。'}
                elif parsed.state_version != self.snapshot['version']:
                    rejection = {'code':'OBSERVED_VERSION_MISMATCH','message':'提案版本不符合本次查詢結果。'}
            except ValidationError:
                pass  # Existing strict schema checks return INVALID_ARGUMENTS.
        result = self.record(name, args, 'model', rejection)
        if name == 'propose_schedule' and result.get('error',{}).get('code') in (
                'STALE_STATE','STATE_REQUIRED','OBSERVED_VERSION_MISMATCH'):
            return self.recover()
        return result

    def recover(self):
        self.trace['proposals'] = []
        while True:
            if self.recoveries >= self.settings.max_recoveries:
                raise DomainError('RECOVERY_LIMIT', '狀態持續變動，已達恢復次數上限，請稍後重新查詢排程。')
            # Each recovery needs both a real state read and proposal attempt.
            if self.calls + 2 > self.settings.max_calls:
                raise DomainError('TOOL_LIMIT', '剩餘工具額度不足以重新查詢及排程，已停止本次流程。')
            self.recoveries += 1
            self.trace['steps'].append({'type':'recovery','attempt':self.recoveries,
                                       'content':'重新查詢狀態後以新版本重算，不保留舊提案。'})
            state = self.record('get_kitchen_state', {}, 'recovery')
            if not state.get('ok'):
                return state
            result = self.record('propose_schedule', {'state_version':state['version'],'strategy':'fifo'}, 'recovery')
            if result.get('error',{}).get('code') != 'STALE_STATE':
                return result


def error_answer(result):
    error = result.get('error',{})
    remedies = {
        'NO_FEASIBLE_TASK':'本次沒有可確認的派工提案。請依受阻原因處理現場狀況，再重新查詢排程。',
        'UNKNOWN_ORDER':'請核對訂單編號後重新查詢；系統沒有此訂單的風險資料。',
        'STALE_STATE':'請重新查詢廚房狀態後再建立提案。',
    }
    reasons = list(dict.fromkeys(b['reason'] for b in result.get('blocked',[])))
    return '\n'.join([error.get('message','工具執行失敗。'), *reasons,
        remedies.get(error.get('code'),'請核對輸入後重試；本次工具操作未成功。')])


def run_agent(store, settings, user_input, planner=None):
    planner = CountedPlanner(planner or (DemoPlanner() if settings.mode == 'demo' else OllamaPlanner(settings)))
    if settings.agent_version == 'before':
        return run_baseline(TraceStore(store, planner), settings, user_input, planner)
    trace = {'id':uuid4().hex, 'created_at':utc_now(), 'mode':settings.mode,
             'model':settings.model if settings.mode == 'ollama' else 'deterministic-demo-not-llm',
             'agent_version':'after', 'user_input':user_input, 'steps':[], 'proposals':[], 'status':'running'}
    messages = [{'role':'system','content':SYSTEM_PROMPT},{'role':'user','content':user_input}]
    workflow = Workflow(store, settings, trace)
    start = monotonic()
    terminal = None
    try:
        # Every non-final model turn must spend at least one tool attempt.
        for _ in range(settings.max_calls + 1):
            raw = planner.next(messages)
            if not isinstance(raw,dict) or not isinstance(raw.get('content') or '',str):
                raise DomainError('MODEL_BAD_RESPONSE','模型輸出不是有效訊息。')
            content = public_content(raw.get('content') or '')
            calls = raw.get('tool_calls') or []
            if not isinstance(calls,list):
                raise DomainError('MODEL_BAD_RESPONSE','模型工具呼叫格式錯誤。')
            if terminal is not None or not calls:
                if terminal is not None and calls:
                    trace['steps'].append({'type':'blocked_followup',
                        'requested_tools':[c.get('function',{}).get('name') for c in calls if isinstance(c,dict) and isinstance(c.get('function'),dict)],
                        'content':'不可恢復的工具錯誤後不再執行後續工具；保留模型原請求供檢查。'})
                if not content and terminal is None:
                    raise DomainError('MODEL_EMPTY_RESPONSE','模型未提供公開回答，請改寫需求後重試。')
                # A state change while the model writes its answer invalidates
                # the proposal too. Recompute and let the model observe it.
                if trace['proposals'] and trace['proposals'][-1]['state_version'] != store.snapshot()['version']:
                    result = workflow.recover()
                    messages.append({'role':'tool','tool_name':'propose_schedule',
                                     'content':json.dumps(result,ensure_ascii=False)})
                    if not result.get('ok'):
                        terminal = result
                    continue
                trace['answer'] = content
                result = terminal or workflow.last_result
                if result is not None and not result.get('ok'):
                    trace.update(model_answer=content, answer_source='tool_error_guard',
                                 answer=error_answer(result), status='tool_error', outcome='handled_error')
                else:
                    trace['status'] = 'completed' if workflow.calls else 'no_tool_response'
                    trace['outcome'] = 'recovered' if workflow.recoveries else 'completed' if workflow.calls else 'no_tool_response'
                trace['steps'].append({'type':'final','content':trace['answer']})
                break
            normalized = []
            for call in calls:
                function = call.get('function') if isinstance(call,dict) else None
                if not isinstance(function,dict) or not isinstance(function.get('name'),str):
                    raise DomainError('MODEL_BAD_RESPONSE','模型工具呼叫缺少有效 function。')
                args = function.get('arguments',{})
                if isinstance(args,str):
                    try: args = json.loads(args)
                    except ValueError: args = None
                normalized.append({'function':{'name':function['name'],'arguments':args}})
            if workflow.calls + len(normalized) > settings.max_calls:
                raise DomainError('TOOL_LIMIT','已達工具呼叫上限，停止本次流程；既有提案尚未確認。')
            messages.append({'role':'assistant','content':content,'tool_calls':normalized})
            for call in normalized:
                name,args = call['function']['name'],call['function']['arguments']
                result = workflow.call(name,args)
                messages.append({'role':'tool','tool_name':name,'content':json.dumps(result,ensure_ascii=False)})
                if not result.get('ok'):
                    terminal = result  # Business/schema errors are not blindly retried.
                    break
        else:
            raise DomainError('TOOL_LIMIT','已達工具循環上限。')
    except DomainError as error:
        trace.update(status='failed',outcome='stopped',answer=error.message,
                     error={'code':error.code,'message':error.message},proposals=[])
        trace['steps'].append({'type':'error','code':error.code,'content':error.message})
    trace.update(tool_calls=workflow.calls,tool_executions=workflow.executions,
                 llm_calls=planner.calls,recovery_count=workflow.recoveries,
                 duration_ms=round((monotonic()-start)*1000))
    store.save_trace(trace)
    return trace
