"""Standalone synchronized timing diagrams and time-binned CSV summaries."""
import csv
import html
import json
import math
import bisect
from pathlib import Path

from .analysis import add_external_current, load_capture


def union_ms(intervals):
    total, last = 0, None
    for a,b in sorted(intervals):
        if last is None or a > last:
            total += b-a
        elif b > last:
            total += b-last
        last = max(last,b) if last is not None else b
    return total


def measure(item, start, end, deep_mapped=()):
    """Window metrics never replace missing samples with numeric zero."""
    if '_index' not in item:
        maximum = -math.inf
        ends = []
        for segment in item['segments']:
            maximum = max(maximum,segment[1])
            ends.append(maximum)
        item['_index'] = ([s[0] for s in item['segments']],ends,[p[0] for p in item['points']])
    starts,ends,stamps = item['_index']
    segments = [s for s in item['segments'][bisect.bisect_right(ends,start):bisect.bisect_left(starts,end)] if s[1] > start]
    points = item['points'][bisect.bisect_left(stamps,start):bisect.bisect_left(stamps,end)]
    spans = [(max(start,s[0]),min(end,s[1])) for s in segments]
    covered = union_ms(spans)
    coverage = covered/(end-start)*100
    if item['kind'] == 'event':
        return (len(points) if item['points'] else None), 'recorded events', None
    if item['kind'] == 'series':
        weight = sum(b-a for a,b in spans)
        value = sum((b-a)*s[2] for (a,b),s in zip(spans,segments))/weight if weight else None
        return value,item['unit'],coverage
    if item['id'].endswith('/sched'):
        busy = union_ms((max(start,s[0]),min(end,s[1])) for s in segments if s[2] != 'idle-task')
        return (100*busy/covered if covered else None),'% scheduled non-idle / covered time',coverage
    if item['id'].endswith('/idle'):
        cpu = int(item['id'].split('/')[1])
        deep = union_ms((max(start,s[0]),min(end,s[1])) for s in segments if s[2] == 'deep')
        return (100*deep/(end-start) if covered and cpu in deep_mapped else None),'% mapped deep / window',coverage
    if item['group'] == 'Threads':
        waiting = union_ms((max(start,s[0]),min(end,s[1])) for s in segments if s[2] in ('R','R+'))
        return (waiting if covered else None),'runnable wait ms',coverage
    return (covered if item['segments'] else None),'recorded duration ms (union)',None


def rows_for(runs, start, end):
    result = []
    for run in runs:
        stop = min(end,run['duration_ms'])
        if stop <= start:
            continue
        for item in run['tracks']:
            value,unit,coverage = measure(item,start,stop,run['deep_mapped'])
            result.append({'image':run['label'],'start_ms':start,'end_ms':stop,'group':item['group'],
                           'track':item['label'],'track_id':item['id'],'value':value,'unit':unit,
                           'coverage_pct':coverage})
    return result


def status(run):
    specs = [
        ('CPU idle',lambda t:t['id'].endswith('/idle')),
        ('CPU frequency',lambda t:t['id'].endswith('/frequency')),
        ('CPU scheduling',lambda t:t['id'].endswith('/sched')),
        ('IRQ / softirq duration',lambda t:t['id'].endswith('/irq')),
        ('Wakeups / migrations',lambda t:t['id'].endswith('/wake')),
        ('Thread states / runnable wait',lambda t:t['group']=='Threads'),
        ('Thermal',lambda t:t['group']=='Thermal'),
        ('Devfreq / frequency limits',lambda t:t['group']=='Frequency / limits' or ('limit' in t['id'])),
        ('Battery / rail energy',lambda t:t['group']=='Power' and t['id']!='external/current'),
        ('External CPU rail current',lambda t:t['id']=='external/current'),
        ('Vendor PCIe / cluster / current',lambda t:t['group']=='Vendor'),
        ('PMU samples',lambda t:t['group']=='PMU (sampled)'),
    ]
    return [(title,sum(bool(t['segments'] or t['points']) for t in run['tracks'] if predicate(t))) for title,predicate in specs]


def write_report(runs, output, bin_ms=100, synthetic=False):
    if not math.isfinite(bin_ms) or bin_ms <= 0:
        raise ValueError('bin-ms must be positive and finite')
    output = Path(output)
    if output.suffix.lower() not in ('.html','.htm'):
        raise ValueError('Trace report output must be .html or .htm')
    maximum = max(r['duration_ms'] for r in runs)
    if math.ceil(maximum/bin_ms) > 100000:
        raise ValueError('Too many CSV bins; increase --bin-ms (maximum 100000 bins)')
    # Model has no machine-specific executable content. Escape HTML/script delimiters.
    payload = json.dumps({'runs':runs},ensure_ascii=True,allow_nan=False).replace('<','\\u003c')
    assets = Path(__file__).with_name('assets')
    page = (assets/'report.html').read_text(encoding='utf-8')
    warnings = []
    for run in runs:
        warnings += ['%s: %s' % (run['label'], warning) for warning in run['warnings']]
    warning_html = ''.join('<li>'+html.escape(w)+'</li>' for w in warnings)
    status_html = []
    families = [title for title,count in status(runs[0])]
    states = [dict(status(run)) for run in runs]
    for title in families:
        status_html.append('<tr><th>'+html.escape(title)+'</th>'+''.join(
            '<td>'+('%d tracks' % s[title] if s[title] else 'N/A — no observations')+'</td>' for s in states)+'</tr>')
    page = page.replace('__CSS__',(assets/'report.css').read_text(encoding='utf-8'))
    page = page.replace('__JS__',(assets/'report.js').read_text(encoding='utf-8'))
    page = page.replace('__DATA__',payload).replace('__STATUS__',''.join(status_html))
    page = page.replace('__HEADERS__',''.join('<th>'+html.escape(r['label'])+'</th>' for r in runs))
    page = page.replace('__WARNINGS__',warning_html or '<li>No nonzero Trace Processor error/loss counters reported. Check recording coverage below.</li>')
    page = page.replace('__BANNER__','<p class="synthetic">Synthetic demo · generated signals, not device measurements</p>' if synthetic else '')
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(page,encoding='utf-8')
    summary = rows_for(runs,0,maximum)
    columns = list(summary[0])
    with output.with_suffix('.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader();writer.writerows(summary)
    with output.with_name(output.stem+'.bins.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns);writer.writeheader()
        for i in range(math.ceil(maximum/bin_ms)):
            writer.writerows(rows_for(runs,i*bin_ms,min(maximum,(i+1)*bin_ms)))
    print(output)


def report(args):
    if not args.disabled and (args.current_disabled or args.state_map_disabled):
        raise ValueError('Disabled current/state mapping requires --disabled')
    if not math.isfinite(args.analysis_timeout) or args.analysis_timeout <= 0:
        raise ValueError('analysis-timeout must be positive and finite')
    inputs = [p for p in [args.enabled,args.disabled,args.state_map_enabled,args.state_map_disabled,
                          args.current_enabled,args.current_disabled] if p]
    output = Path(args.output).resolve()
    targets = [output,output.with_suffix('.csv'),output.with_name(output.stem+'.bins.csv')]
    if any(Path(p).resolve() in targets for p in inputs):
        raise ValueError('Report output would overwrite an input')
    if not 1 <= args.top_threads <= 64:
        raise ValueError('top-threads must be between 1 and 64')
    if not math.isfinite(args.current_max_gap_ms) or args.current_max_gap_ms <= 0:
        raise ValueError('current-max-gap-ms must be positive and finite')
    runs=[]
    for label,path,mapping,current in [('Enable',args.enabled,args.state_map_enabled,args.current_enabled),
                                       ('Disable',args.disabled,args.state_map_disabled,args.current_disabled)]:
        if not path:
            continue
        print('Analyzing '+label+' trace…',flush=True)
        run=load_capture(path,label,args.trace_processor,mapping,args.analysis_timeout,args.top_threads)
        if current:
            add_external_current(run,current,args.current_max_gap_ms)
        runs.append(run)
    write_report(runs,args.output,args.bin_ms)
