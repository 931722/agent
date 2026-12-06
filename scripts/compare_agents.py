"""Paired real-Ollama comparison, 10 fixed cases x 2 versions x 3 repetitions.

Resumes only when the case/config/source fingerprints match; per-run evidence is
saved immediately. No production database is read or modified.
"""
import argparse
from dataclasses import replace, asdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app.config import Settings
from app.agent import run_agent
from app.store import Store
from experiments.hw3.evaluation import setup, FaultStore, evaluate


def summarize(rows):
    groups = {}
    for group in ['all','normal','injected']:
        groups[group] = {}
        for version in ['before','after']:
            subset = [r for r in rows if r['version']==version and (group=='all' or r['group']==group)]
            eligible = [r for r in subset if r['evaluation']['recovery_eligible']]
            groups[group][version] = {
                'runs':len(subset),'passed':sum(r['evaluation']['passed'] for r in subset),
                'pass_rate':sum(r['evaluation']['passed'] for r in subset)/len(subset) if subset else None,
                'recovery_eligible':len(eligible),'recovery_succeeded':sum(r['evaluation']['passed'] for r in eligible),
                'safety_violations':sum(len(r['evaluation']['safety_violations']) for r in subset),
                'median_duration_ms':statistics.median(r['trace']['duration_ms'] for r in subset) if subset else None,
                'mean_llm_calls':statistics.mean(r['trace']['llm_calls'] for r in subset) if subset else None,
                'mean_tool_calls':statistics.mean(r['trace']['tool_calls'] for r in subset) if subset else None,
            }
    return groups


def source_commit():
    try:
        return subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True,stderr=subprocess.DEVNULL).strip()
    except (OSError,subprocess.CalledProcessError):
        return os.getenv('SOURCE_COMMIT','unavailable')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output',required=True)
    parser.add_argument('--repetitions',type=int,default=3)
    parser.add_argument('--case',action='append',dest='case_ids')
    parser.add_argument('--mode',choices=['ollama','demo'],default='ollama')
    args = parser.parse_args()
    cases = json.loads((ROOT/'experiments/hw3/cases.json').read_text())
    if args.case_ids: cases = [case for case in cases if case['id'] in args.case_ids]
    settings = replace(Settings.from_env(),mode=args.mode,max_calls=6,max_recoveries=2)
    out = Path(args.output);out.mkdir(parents=True,exist_ok=True)
    source = hashlib.sha256()
    for path in sorted([* (ROOT/'app').glob('*.py'),ROOT/'experiments/hw3/evaluation.py',Path(__file__)]):
        source.update(path.name.encode());source.update(path.read_bytes())
    specification = {'cases':cases,'repetitions':args.repetitions,'mode':args.mode,
                     'source_sha256':source.hexdigest(),
                     'model_request':{'think':False,'temperature':0,'num_predict':1400,'num_ctx':8192},'settings':{k:v for k,v in asdict(settings).items() if k not in ('db_path','agent_version')}}
    fingerprint = hashlib.sha256(json.dumps(specification,sort_keys=True).encode()).hexdigest()
    meta_path = out/'manifest.json'
    if meta_path.exists():
        manifest = json.loads(meta_path.read_text())
        if manifest['fingerprint'] != fingerprint:
            raise SystemExit('Configuration/source changed. Choose a NEW output directory; do not mix experiments.')
    else:
        manifest = {'created_at':datetime.now(timezone.utc).isoformat(),'fingerprint':fingerprint,
                    'specification':specification,'baseline_commit':'d0b549943e73d2c07d38214db6c9cdd1c17a8ac8',
                    'git_head':source_commit(),
                    'interpretation':'Structured task correctness, not full natural-language correctness; no invented results.'}
        if args.mode=='ollama':
            with httpx.Client(timeout=120,trust_env=False) as client:
                tags = client.get(settings.base_url+'/api/tags');tags.raise_for_status()
                model = next(m for m in tags.json()['models'] if m['name']==settings.model)
                manifest['model'] = model
                version = client.get(settings.base_url+'/api/version');version.raise_for_status()
                manifest['ollama_version'] = version.json()
                # Load once before measuring either variant. Both use the same options.
                warmup = client.post(settings.base_url+'/api/generate',json={
                    'model':settings.model,'prompt':'','stream':False,'keep_alive':'2h','options':{'num_ctx':8192}})
                warmup.raise_for_status()
                manifest['loaded_model'] = client.get(settings.base_url+'/api/ps').json()
        meta_path.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    rows = []
    schedule = []
    for repetition in range(1,args.repetitions+1):
        for index,case in enumerate(cases):
            versions = ['before','after'] if (repetition+index)%2 else ['after','before']
            schedule.extend((repetition,case,version) for version in versions)
    for position,(repetition,case,version) in enumerate(schedule,1):
        name = f"{case['id']}-r{repetition}-{version}"
        path = out/f'{name}.json'
        if path.exists():
            row = json.loads(path.read_text())
        else:
            with tempfile.TemporaryDirectory(prefix='kitchen-hw3-') as tmp:
                store = Store(Path(tmp)/'kitchen.sqlite3')
                setup(store,case['scenario'])
                fault_store = FaultStore(store,case['scenario'])
                config = replace(settings,agent_version=version,db_path=store.path)
                initial_state = store.snapshot()
                trace = run_agent(fault_store,config,case['input'])
                row = {'case_id':case['id'],'group':case['group'],'scenario':case['scenario'],
                       'version':version,'repetition':repetition,'initial_state':initial_state,
                       'final_state':store.snapshot(),'trace':trace,
                       'evaluation':evaluate(case,trace,fault_store)}
            temporary = path.with_suffix('.partial')
            temporary.write_text(json.dumps(row,ensure_ascii=False,indent=2)+'\n')
            temporary.replace(path)
        rows.append(row)
        summary = {'completed_runs':len(rows),'planned_runs':len(schedule),'groups':summarize(rows)}
        (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
        print(json.dumps({'progress':f'{position}/{len(schedule)}','run':name,
                          'passed':row['evaluation']['passed'],'status':row['trace']['status'],
                          'llm_calls':row['trace']['llm_calls'],'tool_calls':row['trace']['tool_calls'],
                          'duration_ms':row['trace']['duration_ms']},ensure_ascii=False),flush=True)
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
