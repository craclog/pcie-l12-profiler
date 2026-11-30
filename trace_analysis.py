"""Event-driven CPU residency analysis. Time unit: integer nanoseconds."""
import csv
import io
import itertools
import math
import shlex
import subprocess
import uuid
from collections import defaultdict
from pathlib import Path

NS = 1_000_000_000
SQL = '''SELECT c.ts AS ts, t.cpu AS cpu, t.name AS kind, CAST(c.value AS INT) AS value
FROM counter c JOIN cpu_counter_track t ON c.track_id=t.id
WHERE t.name IN ('cpuidle','cpufreq') ORDER BY c.ts,c.id'''
BOUNDS = 'SELECT start_ts, end_ts FROM trace_bounds'
LOSS = "SELECT name, idx, value FROM stats WHERE severity IN ('data_loss','error') AND value > 0"


def classify(cpu, value, config):
    if value in (-1, 4294967295):
        return 'active'
    mapping = config.get('idle_state_map', {})
    return mapping.get(cpu, {}).get(str(value), mapping.get('default', {}).get(str(value), 'unclassified'))


def topology(run):
    """Explicit physical clusters only; otherwise clearly named frequency policies."""
    cfg = run['config']
    if cfg.get('clusters'):
        return {k: ['cpu'+str(i) for i in v] for k,v in cfg['clusters'].items()}
    return {k.split('/')[1]+' (policy)': ['cpu'+x for x in v.split() if x.isdigit()]
            for k,v in run['samples'][0]['meta'].items() if k.endswith('/related_cpus')}


def aggregate(events, start, end, cpus, groups, config):
    """Sweep all transition boundaries; no interpolation before first event.
    Bin by elapsed seconds, split exact intervals at each boundary. Unknown stays unknown.
    All-idle is simultaneous software-reported idle, not actual cluster power gating.
    """
    cpus = list(cpus); states = dict.fromkeys(cpus); freqs = dict.fromkeys(cpus)
    bins = [{ 'start': i/NS, 'end': min(i+NS,end-start)/NS,
              'cores': {c: {'active':0,'shallow':0,'deep':0,'unclassified':0,'unknown':0,
                           'freq_ns':{},'active_freq_ns':{},'idle_entries':0} for c in cpus},
              'groups': {g: {'all_idle':0,'any_active':0,'unknown':0} for g in groups}}
            for i in range(0,end-start,NS)]
    def add_interval(a,b):
        while a < b:
            index=(a-start)//NS; stop=min(b,start+(index+1)*NS); dt=stop-a; row=bins[index]
            for c in cpus:
                x=row['cores'][c]; state=states[c] or 'unknown'; x[state]+=dt
                if freqs[c] is not None:
                    f=str(freqs[c]); x['freq_ns'][f]=x['freq_ns'].get(f,0)+dt
                    if state=='active': x['active_freq_ns'][f]=x['active_freq_ns'].get(f,0)+dt
            for g,members in groups.items():
                ss=[states.get(c) for c in members]
                k='any_active' if 'active' in ss else 'all_idle' if ss and all(s in ('shallow','deep','unclassified') for s in ss) else 'unknown'
                row['groups'][g][k]+=dt
            a=stop
    last=start
    for ts, rows in itertools.groupby(events,key=lambda x:x[0]):
        if ts<start: continue
        if ts>=end: break
        add_interval(last,ts); last=ts
        for _,cpu,kind,value in rows:
            c='cpu'+str(cpu)
            if c not in states: continue
            if kind=='cpuidle':
                state=classify(c,value,config)
                if state!='active': bins[(ts-start)//NS]['cores'][c]['idle_entries']+=1
                states[c]=state
            elif kind=='cpufreq' and value>0: freqs[c]=value
    add_interval(last,end)
    return {'bins':bins,'duration':(end-start)/NS,'groups':groups,'source':'Perfetto CPU counter events'}


def query(exe, trace, sql):
    # New wrappers can default to capped Markdown in agent environments.
    # Explicit uncapped CSV also avoids silently dropping long event streams.
    expected = {'start_ts','end_ts'} if sql == BOUNDS else {'name','idx','value'} if sql == LOSS else {'ts','cpu','kind','value'}
    commands = [
        [exe,'query','--format','csv','--max-rows','0','--max-bytes','0',str(trace),sql],
        [exe,'-Q',sql,str(trace)],
    ]
    error = ''
    for command in commands:
        r=subprocess.run(command,capture_output=True,text=True,timeout=180)
        if r.returncode:
            error = r.stderr[-2000:]
            continue
        reader=csv.DictReader(io.StringIO(r.stdout))
        if not expected.issubset(reader.fieldnames or []):
            error = 'expected complete CSV output; use a compatible Trace Processor CLI'
            continue
        rows=list(reader)
        if any(None in row or any(row.get(key) is None for key in expected) for row in rows):
            raise ValueError('trace_processor returned incomplete CSV rows')
        return rows
    raise ValueError('trace_processor failed: '+error)


def analyze(exe, trace, run):
    bounds=query(exe,trace,BOUNDS)[0]; start=int(bounds['start_ts']); end=int(bounds['end_ts'])
    if end<=start: raise ValueError('empty trace')
    loss=query(exe,trace,LOSS)
    if loss: raise ValueError('trace data loss/error counters nonzero; event analysis rejected: '+str(loss[:10]))
    cpus=sorted(set().union(*(s['cpu'] for s in run['samples'])),key=lambda c:int(c[3:]))
    rows=query(exe,trace,SQL)
    if not rows: raise ValueError('no CPU idle/frequency trace events')
    events=((int(r['ts']),int(r['cpu']),r['kind'],int(r['value'])) for r in rows)
    return aggregate(events,start,end,cpus,topology(run),run['config'])


def capture(prefix, duration, destination):
    """Capture on device, pull to host; retain trace privately for reanalysis."""
    remote='/data/misc/perfetto-traces/pcie-ab-'+uuid.uuid4().hex+'.perfetto-trace'
    config=f'''buffers {{ size_kb: 65536 fill_policy: RING_BUFFER }}
duration_ms: {round(duration*1000)}
data_sources {{ config {{ name: "linux.ftrace" ftrace_config {{
 ftrace_events: "power/cpu_idle"
 ftrace_events: "power/cpu_frequency"
 drain_period_ms: 100
}} }} }}'''
    try:
        r=subprocess.run(prefix+['shell','perfetto --txt -c - -o '+shlex.quote(remote)],input=config,capture_output=True,text=True,timeout=duration+40)
        if r.returncode: raise ValueError('Perfetto capture failed: '+r.stderr[-1000:])
        subprocess.run(prefix+['pull',remote,str(destination)],capture_output=True,check=True,timeout=120)
        return None
    except (OSError,ValueError,subprocess.SubprocessError) as e:
        return str(e)
    finally:
        try: subprocess.run(prefix+['shell','rm -f '+shlex.quote(remote)],capture_output=True,timeout=10)
        except (OSError,subprocess.SubprocessError): pass
