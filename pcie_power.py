#!/usr/bin/env python3
"""Read-only Android PCIe A/B power diagnostic collector (Python 3.9+)."""
import argparse
import concurrent.futures
import html
import json
import math
import re
import shlex
import subprocess
import time
import trace_analysis
from pathlib import Path

SCHEMA = 1
BASE = r'''
read -r up rest < /proc/uptime; printf '@uptime\n%s\n' "$up"
printf '@stat\n'; cat /proc/stat
printf '@interrupts\n'; cat /proc/interrupts 2>/dev/null
for c in /sys/devices/system/cpu/cpu[0-9]*; do
  [ -d "$c" ] || continue
  for s in "$c"/cpuidle/state*; do
    [ -d "$s" ] || continue
    for k in name time usage; do
      if read -r v < "$s/$k" 2>/dev/null; then printf '@idle/%s/%s/%s\n%s\n' "${c##*/}" "${s##*/}" "$k" "$v"; fi
    done
  done
done
for p in /sys/devices/system/cpu/cpufreq/policy*; do
  [ -d "$p" ] || continue
  for k in related_cpus scaling_cur_freq; do
    if read -r v < "$p/$k" 2>/dev/null; then printf '@freq/%s/%s\n%s\n' "${p##*/}" "$k" "$v"; fi
  done
  if [ -r "$p/stats/time_in_state" ]; then printf '@freq/%s/time_in_state\n' "${p##*/}"; cat "$p/stats/time_in_state"; fi
done
'''
END = '''read -r up rest < /proc/uptime; printf '@end_uptime\\n%s\\n' "$up"'''


def number(s):
    try:
        n = float(s)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def sections(text):
    result, key = {}, None
    for line in text.splitlines():
        if line.startswith('@'):
            key = line[1:]
            result[key] = []
        elif key is not None:
            result[key].append(line)
    return {k: '\n'.join(v).strip() for k, v in result.items()}


def validate_config(cfg):
    if not isinstance(cfg, dict):
        raise ValueError('config must be an object')
    seen = set()
    for mapping in cfg.get('idle_state_map', {}).values():
        if any(not str(k).isdigit() or v not in ('shallow','deep') for k,v in mapping.items()):
            raise ValueError('idle_state_map values must be shallow/deep with numeric state IDs')
    members = [i for group in cfg.get('clusters', {}).values() for i in group]
    if any(not isinstance(i,int) or i<0 for i in members) or len(members)!=len(set(members)):
        raise ValueError('clusters must contain distinct nonnegative CPU indices')
    for e in cfg.get('metrics', []):
        name = e['name']
        if e['unit'] in ('mA','A','uA','µA','mV','V','uV','µV') or 'rail_current' in name or 'rail_voltage' in name:
            raise ValueError('rail current/voltage collection is not part of this tool')
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', name) or name in seen:
            raise ValueError('invalid or duplicate metric name: ' + name)
        seen.add(name)
        if not e['path'].startswith(('/sys/', '/proc/')) or '..' in e['path'].split('/') or '\n' in e['path']:
            raise ValueError('metric path must be a local /sys/ or /proc/ file')
        if e['kind'] not in ('gauge', 'counter', 'residency') or not isinstance(e['unit'], str):
            raise ValueError('kind must be gauge, counter or residency; unit required')
        if 'description' in e and not isinstance(e['description'],str):
            raise ValueError('description must be a string')
        if number(e.get('scale', 1)) is None or float(e.get('scale', 1)) <= 0:
            raise ValueError('scale must be positive and finite')
        if e['kind'] == 'residency' and e['unit'] != '%':
            raise ValueError('residency uses unit % and scale to seconds')
    for bdf in cfg.get('pci_devices', []):
        if not re.fullmatch(r'[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]', bdf):
            raise ValueError('invalid PCI BDF: ' + bdf)
    return cfg


def make_script(cfg):
    # User-specified files are read with shell quoting; no arbitrary command execution.
    extra = []
    for e in cfg.get('metrics', []):
        extra.append('printf %s\\\\n ' + shlex.quote('@extra/' + e['name']) + '; cat ' + shlex.quote(e['path']) + ' 2>/dev/null; printf "\\n"')
    return BASE + '\n' + '\n'.join(extra) + '\n' + END


def parse_snapshot(raw, cfg):
    sec = sections(raw)
    a, b = number(sec.get('uptime')), number(sec.get('end_uptime'))
    if a is None or b is None or b < a:
        raise ValueError('missing or invalid device uptime')
    out = {'t': (a+b)/2, 'span': b-a, 'cpu': {}, 'metrics': {}, 'meta': {}}
    m = out['metrics']
    for line in sec.get('stat', '').splitlines():
        p = line.split()
        if not p:
            continue
        if re.fullmatch(r'cpu\d+', p[0]) and len(p) >= 9:
            vals = [int(x) for x in p[1:9]]
            out['cpu'][p[0]] = vals
        elif p[0] in ('ctxt', 'intr', 'softirq') and len(p) > 1:
            m['system/'+p[0]] = int(p[1])
    irq_lines = sec.get('interrupts', '').splitlines()
    ncpu = len(re.findall(r'\bCPU\d+\b', irq_lines[0])) if irq_lines else 0
    if ncpu:
        for line in irq_lines[1:]:
            match = re.match(r'\s*(\d+):\s+(.*)', line)
            if not match:
                continue
            irq, tail = match.groups(); p = tail.split()
            if len(p) >= ncpu and all(x.isdigit() for x in p[:ncpu]):
                m['irq/'+irq+' '+ ' '.join(p[ncpu:])] = sum(map(int, p[:ncpu]))
    for k, v in sec.items():
        if k.startswith('idle/'):
            if k.endswith('/name'):
                out['meta'][k[:-5]] = v
            elif v.isdigit():
                m[k] = int(v)
        elif k.startswith('freq/'):
            if k.endswith('/related_cpus'):
                out['meta'][k] = v
            elif k.endswith('/scaling_cur_freq') and v.isdigit():
                m[k] = int(v)
            elif k.endswith('/time_in_state'):
                for line in v.splitlines():
                    p = line.split()
                    if len(p) == 2 and all(x.isdigit() for x in p):
                        m[k+'/'+p[0]] = int(p[1])
        elif k.startswith('extra/'):
            n = int(v) if re.fullmatch(r'[+-]?\d+', v) else number(v)
            if n is not None:
                m[k] = n
    if not out['cpu']:
        raise ValueError('no per-CPU /proc/stat data; check adb permissions')
    return out


def adb_prefix(serial):
    return ['adb'] + (['-s', serial] if serial else [])


def shell(prefix, command, timeout=15):
    return subprocess.run(prefix+['shell', command], text=True, capture_output=True, timeout=timeout)


def pci_status(prefix, cfg, use_su=False):
    result = {}
    for bdf in cfg.get('pci_devices', []):
        for state in ('l1_aspm', 'l1_1_aspm', 'l1_2_aspm', 'l1_2_pcipm'):
            path = f'/sys/bus/pci/devices/{bdf}/link/{state}'
            cmd = 'cat '+shlex.quote(path)
            if use_su:
                cmd = 'su 0 sh -c '+shlex.quote(cmd)
            r = shell(prefix, cmd)
            result[bdf+'/'+state] = r.stdout.strip() if r.returncode == 0 else None
    return result


def parse_pmu(raw):
    # --verbose supplies unscaled cumulative raw counts and exact enabled/running ns.
    blocks=[]; rows={}; verbose={}
    for line in raw.splitlines():
        v=re.search(r'([\w.:-]+)\(tid -?\d+, cpu (\d+)\): count (\d+), time_enabled (\d+), time running (\d+)',line)
        if v:
            event,cpu,count,enabled,running=v.groups(); en,ru=int(enabled),int(running)
            verbose[f'cpu{cpu}/{event}']={'count':int(count),'enabled':en,'running':ru,'coverage_pct':100*ru/en if en else 0}
        match=re.match(r'^\s*(\d+)\s+([\d,]+)\s+([\w.:-]+)\s*(.*)$',line)
        if match:
            cpu,count,event,tail=match.groups(); pct=re.search(r'\((\d+(?:\.\d+)?)%\)',tail)
            rows[f'cpu{cpu}/{event}']={'count':int(count.replace(',','')),'coverage_pct':float(pct[1]) if pct else None}
        d=re.search(r'Total test time:\s*([\d.]+)\s*seconds',line)
        if d:
            blocks.append({'t':float(d[1]),'rows':verbose or rows}); rows={}; verbose={}
    if not blocks: return {'rows':{},'duration':None,'intervals':[]}
    intervals=[]; previous={'t':0,'rows':{}}
    for b in blocks:
        if b['t']<=previous['t']: continue
        rr={}
        for key,r in b['rows'].items():
            old=previous['rows'].get(key,{'count':0,'enabled':0,'running':0} if previous['t']==0 else {})
            if not old or 'enabled' not in r or 'enabled' not in old: continue
            count=r['count']-old['count']; en=r['enabled']-old['enabled']; ru=r['running']-old['running']
            if count>=0 and en>0 and 0<ru<=en:
                rr[key]={'count':count,'coverage_pct':100*ru/en}
        intervals.append({'start':previous['t'],'end':b['t'],'rows':rr}); previous=b
    return {'rows':blocks[-1]['rows'],'duration':blocks[-1]['t'],'intervals':intervals}


def pmu_run(prefix, args):
    # Group cycles and instructions for comparable IPC; additional events can multiplex.
    command = ['simpleperf','stat','-a','--per-core','--group','cpu-cycles,instructions','--duration',str(args.duration),'--interval','1000','--verbose']
    if args.pmu_extra:
        command += ['-e', args.pmu_extra]
    if args.su:
        command = ['su','0'] + command
    try:
        r = shell(prefix, shlex.join(command), args.duration+25)
        raw = r.stdout+'\n'+r.stderr
        parsed = parse_pmu(raw) if r.returncode == 0 else {'rows': {}, 'duration': None, 'intervals': []}
        return dict(parsed, raw=raw, returncode=r.returncode)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {'rows': {}, 'duration': None, 'raw': str(e), 'returncode': -1}


def collect(args):
    cfg = validate_config(json.loads(Path(args.config).read_text()) if args.config else {})
    prefix = adb_prefix(args.serial)
    script = make_script(cfg)
    if args.su:
        script = 'su 0 sh -c '+shlex.quote(script)
    out = Path(args.out)
    if out.exists() and not args.overwrite:
        raise ValueError(f'{out} already exists (use --overwrite intentionally)')
    if args.trace_processor and out.with_suffix('.perfetto-trace').exists() and not args.overwrite:
        raise ValueError('trace output already exists; use --overwrite intentionally')
    check = pci_status(prefix, cfg, args.su)
    samples, warnings = [], []
    start = time.monotonic()
    def snapshot():
        r = shell(prefix, script)
        if r.returncode != 0:
            raise ValueError('adb snapshot failed: '+r.stderr.strip())
        return parse_snapshot(r.stdout, cfg)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    future = pool.submit(pmu_run, prefix, args) if args.pmu else None
    trace_path=out.with_suffix('.perfetto-trace')
    out.parent.mkdir(parents=True,exist_ok=True)
    trace_future=pool.submit(trace_analysis.capture,prefix,args.duration,trace_path) if args.trace_processor else None
    try:
        targets = [i*args.interval for i in range(math.ceil(args.duration/args.interval))] + [args.duration]
        for target in targets:
            delay = start+target-time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif target != args.duration and -delay >= args.interval:
                warnings.append(f'skipped late sample at {target:.2f}s')
                continue
            try:
                s = snapshot()
                if samples and s['t'] <= samples[-1]['t']:
                    raise ValueError('non-monotonic uptime')
                samples.append(s)
            except (ValueError, subprocess.TimeoutExpired) as e:
                warnings.append(f'{target:.2f}s: {e}')
            print(f'\r{args.label}: {target:.1f}/{args.duration:g}s, {len(samples)} samples', end='', flush=True)
        print()
        pmu = future.result() if future else None
        trace_error=trace_future.result() if trace_future else None
    finally:
        pool.shutdown(wait=True)
    if len(samples) < 2:
        raise ValueError('fewer than two usable snapshots; no report generated')
    elapsed = samples[-1]['t']-samples[0]['t']
    if abs(elapsed-args.duration) > max(1, args.interval):
        warnings.append(f'actual measurement span {elapsed:.2f}s differs from requested duration')
    if any(s['span'] > args.interval*.5 for s in samples):
        warnings.append('some snapshots took more than half the sample interval; collector overhead may be significant')
    if pmu and (pmu['returncode'] or not pmu['rows'] or not pmu['duration']):
        warnings.append('PMU unavailable or unparsed; inspect raw PMU output')
    run = {'schema': SCHEMA, 'label': args.label, 'mode': 'device', 'duration_requested': args.duration, 'interval': args.interval, 'config': cfg, 'pci_before': check, 'pci_after': pci_status(prefix, cfg, args.su), 'samples': samples, 'warnings': warnings, 'pmu': pmu}
    if args.trace_processor:
        try:
            if trace_error: raise ValueError(trace_error)
            run['trace_analysis']=trace_analysis.analyze(args.trace_processor,trace_path,run)
        except (ValueError,OSError,KeyError,IndexError,subprocess.SubprocessError) as e:
            run['warnings'].append('Event trace unavailable: '+str(e))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(run, indent=2, allow_nan=False), encoding='utf-8')
    print(out)
    return run


def metric_spec(key, config):
    if key.startswith('idle/'):
        return ('residency', 1e-6, '%') if key.endswith('/time') else ('counter', 1, 'entries/s')
    if key.startswith('freq/'):
        # time_in_state is in USER_HZ units (10 ms per kernel documentation).
        return ('residency', .01, '%') if '/time_in_state/' in key else ('gauge', .001, 'MHz')
    if key.startswith('extra/'):
        e = next(e for e in config.get('metrics', []) if e['name'] == key[6:])
        return e['kind'], float(e.get('scale', 1)), e['unit']
    return 'counter', 1, 'events/s'


def cpu_busy(a, b):
    d = [y-x for x,y in zip(a,b)]
    if min(d) < 0 or sum(d) <= 0:
        return None
    # iowait is not CPU execution; guest fields are already included in user/nice.
    return 100*(sum(d)-d[3]-d[4])/sum(d)


def series(run):
    samples = run['samples']; t0 = samples[0]['t']; result = {}
    def add(key, unit, t, value, weight):
        item = result.setdefault(key, {'unit':unit, 'points':[]})
        item['points'].append([t, value, weight])
    for a,b in zip(samples,samples[1:]):
        dt = b['t']-a['t']
        if dt <= 0:
            continue
        t = b['t']-t0
        for cpu in sorted(a['cpu'].keys() | b['cpu'].keys()):
            val = cpu_busy(a['cpu'][cpu],b['cpu'][cpu]) if cpu in a['cpu'] and cpu in b['cpu'] else None
            add('busy/'+cpu, '%', t, val, dt)
        for k in sorted(a['metrics'].keys() | b['metrics'].keys()):
            kind, scale, unit = metric_spec(k, run['config'])
            x,y = a['metrics'].get(k),b['metrics'].get(k)
            val = None
            if x is not None and y is not None:
                if kind == 'gauge':
                    val = (x+y)/2*scale
                elif y >= x:
                    val = (y-x)*scale/dt*(100 if kind == 'residency' else 1)
            add(k,unit,t,val,dt)
    # Configured but never readable metrics must be visible as N/A.
    for e in run['config'].get('metrics', []):
        result.setdefault('extra/'+e['name'], {'unit': e['unit'], 'points': []})
    for key,item in result.items():
        good = [p for p in item['points'] if p[1] is not None]
        covered = sum(p[2] for p in good)
        item['mean'] = sum(p[1]*p[2] for p in good)/covered if covered else None
        item['coverage'] = 100*covered/(samples[-1]['t']-t0)
    p = run.get('pmu') or {}
    if p.get('duration') and p['duration'] > 0:
        for key, row in p['rows'].items():
            result['pmu/'+key] = {'unit':'events/s', 'points':[], 'mean':row['count']/p['duration'] if row['coverage_pct'] != 0 else None, 'coverage':row['coverage_pct']}
        for key in p['rows']:
            if key.endswith('/cpu-cycles'):
                cpu = key.split('/')[0]; c = p['rows'][key]; i = p['rows'].get(cpu+'/instructions')
                if i and c['count'] and c['coverage_pct'] != 0 and i['coverage_pct'] != 0:
                    cov = min(c['coverage_pct'],i['coverage_pct']) if None not in (c['coverage_pct'],i['coverage_pct']) else None
                    result['pmu/'+cpu+'/IPC'] = {'unit':'insn/cycle','points':[], 'mean':i['count']/c['count'], 'coverage':cov}
    return result


def esc(x):
    return html.escape(str(x), quote=True)


def fmt(x):
    return 'N/A' if x is None else f'{x:,.3f}'.rstrip('0').rstrip('.')


def plot(key, left, right):
    a,b = left.get(key,{}),right.get(key,{})
    allpts = [p for s in (a,b) for p in s.get('points',[]) if p[1] is not None]
    if not allpts:
        return ''
    xmax = max(p[0] for p in allpts) or 1
    ymin = min(0, min(p[1] for p in allpts)); ymax = max(p[1] for p in allpts)
    if ymax <= ymin:
        ymax = ymin+1
    def xy(p):
        return f'{52+530*p[0]/xmax:.1f},{152-120*(p[1]-ymin)/(ymax-ymin):.1f}'
    lines = []
    for item,color in [(a,'#1976a3'),(b,'#d16b21')]:
        segment = []
        for p in item.get('points',[]) + [[0,None,0]]:
            if p[1] is None:
                if segment:
                    if len(segment)==1:
                        x,y=segment[0].split(','); lines.append(f'<circle cx="{x}" cy="{y}" r="2.5" fill="{color}"/>')
                    else:
                        lines.append(f'<polyline points="{" ".join(segment)}" fill="none" stroke="{color}" stroke-width="2"/>')
                segment=[]
            else:
                segment.append(xy(p))
    ticks = ''.join(f'<path d="M52 {152-i*30}H582" stroke="#dbe2e9"/><text x="47" y="{155-i*30}" text-anchor="end">{esc(fmt(ymin+(ymax-ymin)*i/4))}</text>' for i in range(5))
    return f'<details><summary>{esc(key)} · {esc(a.get("unit",b.get("unit")))}</summary><svg viewBox="0 0 600 180" role="img" aria-label="{esc(key)} time series"><g font-size="10" fill="#46576a">{ticks}<text x="52" y="170">0 s</text><text x="582" y="170" text-anchor="end">{xmax:.1f} s</text></g>{"".join(lines)}</svg></details>'


def report(a,b,out):
    from dashboard import report as render
    return render(a,b,out)


def demo(label,disabled):
    from dashboard import demo as generate
    return generate(label,disabled)


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True)
    c=sub.add_parser('collect',help='collect an individual run using adb')
    c.add_argument('--label',required=True);c.add_argument('--out',required=True);c.add_argument('--duration',type=float,default=60);c.add_argument('--interval',type=float,default=1);c.add_argument('--serial');c.add_argument('--config');c.add_argument('--su',action='store_true',help='use su 0 on a rooted test device');c.add_argument('--pmu',action='store_true');c.add_argument('--pmu-extra',help='comma-separated simpleperf event names, e.g. stalled-cycles-backend');c.add_argument('--overwrite',action='store_true');c.add_argument('--trace-processor',metavar='PATH',help='capture Perfetto and analyze using trace_processor_shell at PATH')
    r=sub.add_parser('report',help='compare two JSON runs');r.add_argument('a',nargs='?');r.add_argument('b',nargs='?');r.add_argument('--enable');r.add_argument('--disable');r.add_argument('--out',default='comparison.html')
    d=sub.add_parser('demo',help='generate clearly marked synthetic example');d.add_argument('--out-dir',default='demo-output')
    args=p.parse_args()
    try:
        if args.cmd=='collect':
            if not math.isfinite(args.interval) or not math.isfinite(args.duration) or not 0.2<=args.interval<=args.duration<=86400 or args.duration/args.interval>10000: raise ValueError('require 0.2 <= interval <= duration <= 86400 and at most 10000 intervals')
            if args.pmu_extra and not args.pmu: raise ValueError('--pmu-extra requires --pmu')
            collect(args)
        elif args.cmd=='report':
            a,b=args.enable or args.a,args.disable or args.b
            if not a or not b or (args.enable and args.a) or (args.disable and args.b): raise ValueError('provide --enable and --disable JSON paths or two positional paths')
            report(json.loads(Path(a).read_text()),json.loads(Path(b).read_text()),args.out)
        else:
            folder=Path(args.out_dir);folder.mkdir(parents=True,exist_ok=True)
            a,b=demo('L1.2 ENABLE (DEMO)',False),demo('L1.2 DISABLE (DEMO)',True)
            for n,v in [('enable',a),('disable',b)]: (folder/(n+'.json')).write_text(json.dumps(v,indent=2),encoding='utf-8')
            report(a,b,folder/'comparison.html')
    except (ValueError,OSError,KeyError,subprocess.TimeoutExpired) as e:
        p.exit(1,f'error: {e}\n')

if __name__=='__main__': main()
