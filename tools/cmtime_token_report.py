#!/usr/bin/env python3
"""Validate deferred UDMA token profiles and summarize wall/thread-CPU substages."""
import argparse
from collections import defaultdict
import csv
from pathlib import Path
import statistics
import sys

from cmtime_report import distribution

SPANS=('total','calloc','ummu','token_cmd')
AXES=('role','mgmt_proto','connections','segment_bytes','seg_pre_jetty','token_id_mode','tp_aware','phase','mode')
NUMERIC=('pid','tid','seq','attempted','errno','ummu_rc','cmd_rc','clock_ok',
         *(f'{stage}_{kind}_ns' for stage in SPANS for kind in ('wall','cpu')))


def fields(line):
    result={}
    for item in line.split()[1:]:
        name,value=item.split('=',1)
        if name in result:
            raise ValueError(f'Duplicate profile field: {name}')
        result[name]=value
    if result.get('version')!='1':
        raise ValueError('Unsupported token profile version')
    return result


def read_log(path,phase='measure',require_parent=False):
    contexts,records,summaries,outer={},{},{},defaultdict(list)
    api=defaultdict(list)
    active_pid=None
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if line.startswith('token_timing_context '):
            row=fields(line)
            pid=int(row['pid'])
            if pid in contexts:
                raise ValueError(f'{path}: duplicate PID context; keep host/process logs separate')
            for name in ('connections','segment_bytes','seg_pre_jetty','tp_aware'):
                row[name]=int(row[name])
            if row['connections']<1 or row['segment_bytes']<0 or row['seg_pre_jetty'] not in (0,1) or row['tp_aware'] not in (0,1):
                raise ValueError('Invalid profile context values')
            if row['role'] not in ('client','server') or row['mgmt_proto'] not in ('tcp','ub') or row['token_id_mode'] not in ('none','table','entry'):
                raise ValueError('Invalid profile context mode')
            contexts[pid]=row
            active_pid=pid
        elif line.startswith('stage_samples_ns alloc_token_id ') and active_pid is not None:
            outer[active_pid].extend(map(int,line.split()[2:]))
        elif line.startswith('stage_samples_ns alloc_token_id_api ') and active_pid is not None:
            api[active_pid].extend(map(int,line.split()[2:]))
        elif line.startswith('udma_token_timing '):
            row=fields(line)
            for name in NUMERIC:
                row[name]=int(row[name])
            if row['pid']<1 or row['seq']<1 or row['tid']<1 or row['mode'] not in ('table','entry') or row['status'] not in ('ok','failed'):
                raise ValueError('Invalid token sample identity or status')
            if row['phase'] not in ('startup','warmup','measure','verify','shutdown','unspecified'):
                raise ValueError('Invalid token sample phase')
            if any(row[f'{stage}_{kind}_ns']<0 for stage in SPANS for kind in ('wall','cpu')):
                raise ValueError('Negative token duration')
            if row['clock_ok']!=1:
                raise ValueError(f'{path}: invalid token profile clock')
            if row['status']=='ok' and (row['attempted']!=15 or row['ummu_rc'] or row['cmd_rc']):
                raise ValueError('Successful allocation has missing/failed substages')
            if sum(row[f'{stage}_wall_ns'] for stage in SPANS[1:])>row['total_wall_ns']:
                raise ValueError('Child windows exceed provider total')
            records.setdefault(row['pid'],[]).append(row)
        elif line.startswith('udma_token_timing_summary '):
            row=fields(line)
            pid=int(row['pid'])
            if pid in summaries:
                raise ValueError(f'{path}: duplicate provider summary')
            summaries[pid]={key:int(row[key]) for key in ('records','dropped','incomplete','clock_errors')}
    if not records or set(records)!=set(summaries):
        raise ValueError(f'{path}: provider samples/summary missing; rebuild and load the patched UDMA provider')
    selected,parent_checks=[],[]
    for pid,rows in records.items():
        summary=summaries[pid]
        if any(summary[key] for key in ('dropped','incomplete','clock_errors')):
            raise ValueError(f'{path}: provider trace loss or clock error: {summary}')
        if summary['records']!=len(rows) or sorted(row['seq'] for row in rows)!=list(range(1,len(rows)+1)):
            raise ValueError(f'{path}: missing or duplicate token samples')
        context=contexts.get(pid,{name:'unknown' for name in AXES[:7]})
        if require_parent and pid not in contexts:
            raise ValueError(f'{path}: missing benchmark PID context for parent samples')
        measured=[row for row in rows if row['phase']=='measure']
        if pid in contexts and context['segment_bytes']:
            expected=context['connections'] if context['seg_pre_jetty'] else 1
            if all(row['status']=='ok' for row in measured) and len(measured)!=expected:
                raise ValueError(f'{path}: measured token count {len(measured)} differs from {expected}')
            if any(row['mode']!=context['token_id_mode'] for row in measured):
                raise ValueError(f'{path}: provider token mode differs from benchmark configuration')
        if require_parent and pid in contexts and context['segment_bytes'] and not outer[pid]:
            raise ValueError(f'{path}: missing measured alloc_token_id parent samples')
        if outer[pid] or api[pid]:
            # run_step issues synchronous calls in index order. Match before
            # aggregation so that an oversized sample cannot hide another.
            successful=sorted((r for r in measured if r['status']=='ok'),key=lambda r:r['seq'])
            provider=[row['total_wall_ns'] for row in successful]
            if len({row['tid'] for row in successful})>1:
                raise ValueError(f'{path}: cannot pair multiple provider threads with serial token samples')
            if len(outer[pid])!=len(provider) or any(a<b for a,b in zip(outer[pid],provider)):
                raise ValueError(f'{path}: parent token samples do not cover provider records')
            if api[pid] and (len(api[pid])!=len(provider) or any(
                    not a>=b>=c for a,b,c in zip(outer[pid],api[pid],provider))):
                raise ValueError(f'{path}: token API samples are not nested between benchmark and provider')
            for i,row in enumerate(successful):
                row['outer_ns']=outer[pid][i]
                row['outer_minus_provider_ns']=outer[pid][i]-provider[i]
                if api[pid]:
                    row['api_ns']=api[pid][i]
                    row['outer_minus_api_ns']=outer[pid][i]-api[pid][i]
                    row['api_minus_provider_ns']=api[pid][i]-provider[i]
            parent_checks.append({'source':str(path),'pid':pid,'outer_samples':len(outer[pid]),
                                  'outer_sum_ns':sum(outer[pid]),'provider_sum_ns':sum(provider),
                                  'wrapper_and_trace_overhead_ns':sum(outer[pid])-sum(provider)})
        for row in rows:
            if phase=='all' or row['phase']==phase:
                selected.append({**{name:context[name] for name in AXES[:7]},**row,'source':str(path)})
    if not selected:
        raise ValueError(f'{path}: no samples for phase={phase}')
    return selected,parent_checks


def write_csv(path,rows,columns):
    with path.open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,columns,extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def summarize(rows):
    groups=defaultdict(list)
    for row in rows:
        if row['status']=='ok':
            groups[tuple(row[name] for name in AXES)].append(row)
    result=[]
    for key,items in sorted(groups.items(),key=lambda item:tuple(map(str,item[0]))):
        for stage in (*SPANS,'other'):
            if stage=='other':
                wall=[row['total_wall_ns']-sum(row[f'{name}_wall_ns'] for name in SPANS[1:]) for row in items]
                cpu=[max(0,row['total_cpu_ns']-sum(row[f'{name}_cpu_ns'] for name in SPANS[1:])) for row in items]
            else:
                wall=[row[f'{stage}_wall_ns'] for row in items]
                cpu=[row[f'{stage}_cpu_ns'] for row in items]
            result.append({**dict(zip(AXES,key)),'stage':stage,
                           'processes':len({(row['source'],row['pid']) for row in items}),
                           'avg_wall_us':statistics.fmean(wall)/1000,'avg_thread_cpu_us':statistics.fmean(cpu)/1000,
                           'avg_wall_minus_cpu_us':statistics.fmean(max(0,w-c) for w,c in zip(wall,cpu))/1000,
                           'sum_wall_us':sum(wall)/1000,**distribution(wall,1000)})
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('logs',type=Path,nargs='+',help='Raw process logs or result directories')
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--phase',choices=('measure','warmup','startup','verify','shutdown','unspecified','all'),default='measure')
    parser.add_argument('--require-parent',action='store_true',help='Require alloc_token_id outer samples in benchmark logs')
    args=parser.parse_args()
    try:
        paths={p.resolve() for item in args.logs for p in (item.rglob('*.log') if item.is_dir() else [item])}
        if not paths:
            raise ValueError('No raw .log files found')
        rows,parents=[],[]
        for path in sorted(paths):
            samples,checks=read_log(path,args.phase,args.require_parent)
            rows.extend(samples); parents.extend(checks)
        summary=summarize(rows)
        args.out.mkdir(parents=True,exist_ok=True)
        write_csv(args.out/'token-samples.csv',rows,(*AXES,'source',*NUMERIC,'status','outer_ns',
                  'api_ns','outer_minus_api_ns','api_minus_provider_ns','outer_minus_provider_ns'))
        write_csv(args.out/'token-summary.csv',summary,(*AXES,'stage','processes','avg_wall_us','avg_thread_cpu_us',
                  'avg_wall_minus_cpu_us','sum_wall_us','percentile_samples','p50_us','p99_us','p99_tail_samples'))
        write_csv(args.out/'parent-checks.csv',parents,('source','pid','outer_samples','outer_sum_ns',
                  'provider_sum_ns','wrapper_and_trace_overhead_ns'))
        failures=sum(row['status']!='ok' for row in rows)
        lines=['# Token 分配分段统计','',f'采样 {len(rows)} 次；失败 {failures} 次；phase={args.phase}。',
               'wall_minus_cpu 为墙钟减线程 CPU 时间，包含阻塞和调度等待。',
               'total 为父窗口，calloc/ummu/token_cmd/other 为子项，分别比较。',
               '', '| 管理通道 | 端 | N | 独立段 | token | 分段 | 样本 | wall 均值 µs | CPU 均值 µs | wall−CPU µs |',
               '| --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: |']
        for row in summary:
            lines.append(f"| {row['mgmt_proto']} | {row['role']} | {row['connections']} | {row['seg_pre_jetty']} | "
                         f"{row['mode']} | {row['stage']} | {row['percentile_samples']} | {row['avg_wall_us']:.3f} | "
                         f"{row['avg_thread_cpu_us']:.3f} | {row['avg_wall_minus_cpu_us']:.3f} |")
        (args.out/'token-report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
        print(f'{len(rows)} token profiles, {failures} failed allocations: {args.out}')
        return 1 if failures else 0
    except (OSError,ValueError,KeyError) as exc:
        print(exc,file=sys.stderr)
        return 1


if __name__=='__main__':
    sys.exit(main())
