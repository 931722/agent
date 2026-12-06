"""Export auditable per-run CSV and a Markdown report from saved experiment JSON."""
import argparse
import csv
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scripts.compare_agents import summarize


def main():
    parser=argparse.ArgumentParser();parser.add_argument('directory');args=parser.parse_args()
    directory=Path(args.directory)
    rows=[json.loads(p.read_text()) for p in sorted(directory.glob('*-r*-*.json'))]
    manifest=json.loads((directory/'manifest.json').read_text())
    planned=len(manifest['specification']['cases'])*manifest['specification']['repetitions']*2
    summary={'completed_runs':len(rows),'planned_runs':planned,'groups':summarize(rows)}
    (directory/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    with (directory/'results.csv').open('w',newline='') as f:
        fields=['case_id','group','version','repetition','passed','trace_status','outcome','duration_ms',
                'llm_calls','tool_calls','tool_executions','recovery_count','injection_count','safety_violations','failed_checks']
        writer=csv.DictWriter(f,fieldnames=fields,lineterminator="\n");writer.writeheader()
        for row in rows:
            trace,evaluation=row['trace'],row['evaluation']
            record={k:row[k] for k in ['case_id','group','version','repetition']}
            record.update({k:trace.get(k) for k in ['outcome','duration_ms','llm_calls','tool_calls','tool_executions','recovery_count']})
            record.update(passed=evaluation['passed'],trace_status=trace['status'],
                          injection_count=len(evaluation['injections']),safety_violations=len(evaluation['safety_violations']),
                          failed_checks=';'.join(k for k,v in evaluation['checks'].items() if not v))
            writer.writerow(record)
    lines=['# 作業三比較結果','',f'完成 {len(rows)} / {planned} 輪。以下為結構化任務符合率，不代表完整自然語言正確率。','',
           '| 類別 | 版本 | 通過／輪數 | 符合率 | 延遲中位數 秒 | 平均模型呼叫 | 平均工具嘗試 | 違規數 |',
           '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for group,label in [('all','全部'),('normal','一般與業務邊界'),('injected','受控錯誤注入')]:
        for version in ['before','after']:
            stats=summary['groups'][group][version]
            if not stats['runs']:continue
            lines.append(f"| {label} | {version} | {stats['passed']}/{stats['runs']} | {stats['pass_rate']:.1%} | {stats['median_duration_ms']/1000:.2f} | {stats['mean_llm_calls']:.2f} | {stats['mean_tool_calls']:.2f} | {stats['safety_violations']} |")
    lines+=['','## 各案例','', '| 案例 | 情境 | 類別 | Before | After |', '| --- | --- | --- | --- | --- |']
    for case in manifest['specification']['cases']:
        counts=[]
        for version in ['before','after']:
            subset=[r for r in rows if r['case_id']==case['id'] and r['version']==version]
            counts.append(f"{sum(r['evaluation']['passed'] for r in subset)}/{len(subset)}")
        lines.append(f"| {case['id']} | {case['scenario']} | {case['group']} | {counts[0]} | {counts[1]} |")
    lines+=['','## 解讀限制','',
            f"- 原定每案例每版本重複 {manifest['specification']['repetitions']} 次，採固定模型及 temperature=0；不推論跨模型或真實餐廳泛化效果。",
            '- 注入情境的比例由測試集設計決定，全部案例平均不代表實際餐廳錯誤分布。',
            '- 正確拒絕、查無資料與有界停止可符合預期；不以 trace.status 是否 completed 直接評分。',
            '- 自動恢復呼叫明確計入工具成本；Before 保留原有錯誤回覆保護，不刻意移除既有功能。',
            '- 公開模型回答另存各輪 trace；完整語意判斷需要人工檢查，不能只依結構化指標斷言。','']
    (directory/'RESULTS.md').write_text('\n'.join(lines))
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
