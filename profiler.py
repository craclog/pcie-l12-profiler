#!/usr/bin/env python3
"""Read-only Android CPU/PCIe power experiment collector and offline report."""
import argparse
import csv
import html
import json
import math
import re
import shlex
import subprocess
import time
from pathlib import Path

# One ADB shell per snapshot; no device files written or settings changed.
SCRIPT = r'''
show() {
    if [ -r "$2" ]; then
        printf '@%s\n' "$1"
        cat "$2" 2>/dev/null
    fi
}
show uptime /proc/uptime
show stat /proc/stat
show interrupts /proc/interrupts
for c in /sys/devices/system/cpu/cpu[0-9]*; do
    [ -d "$c" ] || continue
    n=${c##*/}
    for s in "$c"/cpuidle/state*; do
        [ -d "$s" ] || continue
        k=${s##*/}
        show idle/$n/$k/name "$s/name"
        show idle/$n/$k/time "$s/time"
        show idle/$n/$k/usage "$s/usage"
    done
done
for p in /sys/devices/system/cpu/cpufreq/policy*; do
    [ -d "$p" ] || continue
    n=${p##*/}
    show freq/$n/cpus "$p/related_cpus"
    show freq/$n/current "$p/scaling_cur_freq"
    show freq/$n/tis "$p/stats/time_in_state"
done
'''

def adb(args, serial=None, timeout=30):
    cmd = ['adb'] + (['-s', serial] if serial else []) + args
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=timeout).stdout
    except FileNotFoundError as e:
        raise RuntimeError('adb not found; install Android platform-tools') from e
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f'ADB failed: {e.stderr.strip()}') from e


def config_load(path):
    data = json.loads(Path(path).read_text()) if path else {'metrics': []}
    names = set()
    for m in data['metrics']:
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', m['name']) or m['name'] in names:
            raise ValueError('Invalid or duplicate metric name')
        names.add(m['name'])
        if not m['path'].startswith(('/sys/', '/proc/')) or '\n' in m['path']:
            raise ValueError('Only single-line /sys or /proc paths allowed')
        if m['kind'] not in ('counter', 'gauge') or not math.isfinite(float(m.get('scale', 1))):
            raise ValueError('Invalid kind or scale')
        if not isinstance(m['unit'], str):
            raise ValueError('Unit must be a string')
        if 'description' in m and not isinstance(m['description'], str):
            raise ValueError('Description must be a string')
    return data


def sections(raw):
    out, key = {}, None
    for line in raw.splitlines():
        if line.startswith('@'):
            key = line[1:]
            out[key] = []
        elif key is not None:
            out[key].append(line)
    return {k: '\n'.join(v).strip() for k, v in out.items()}


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def snapshot(raw, config):
    s = sections(raw)
    uptime = number(s.get('uptime', '').split()[0]) if s.get('uptime') else None
    if uptime is None or not s.get('stat'):
        raise ValueError('Missing /proc/uptime or /proc/stat')
    result = {'t': uptime, 'cpu': {}, 'idle': {}, 'freq': {}, 'irq': {}, 'custom': {}}
    for line in s['stat'].splitlines():
        a = line.split()
        if a and re.fullmatch(r'cpu\d+', a[0]) and len(a) >= 9:
            # guest/guest_nice already included in user/nice.
            result['cpu'][a[0]] = [int(x) for x in a[1:9]]
        elif a and a[0] in ('ctxt', 'intr', 'softirq') and len(a) > 1:
            result[a[0]] = int(a[1])
    for k, v in s.items():
        if k.startswith('idle/'):
            _, cpu, state, field = k.split('/')
            result['idle'].setdefault(f'{cpu}/{state}', {})[field] = v if field == 'name' else number(v)
        elif k.startswith('freq/'):
            _, policy, field = k.split('/')
            f = result['freq'].setdefault(policy, {})
            if field == 'tis':
                f[field] = {a[0]: int(a[1]) for line in v.splitlines() if len(a := line.split()) == 2 and all(x.isdigit() for x in a)}
            else:
                f[field] = v if field == 'cpus' else number(v)
    lines = s.get('interrupts', '').splitlines()
    if lines:
        ncpu = len(re.findall(r'CPU\d+', lines[0]))
        for line in lines[1:]:
            irq, sep, body = line.partition(':')
            a = body.split()
            if sep and ncpu and len(a) >= ncpu and all(x.isdigit() for x in a[:ncpu]):
                name = irq.strip() + ' ' + ' '.join(a[ncpu:])
                result['irq'][name] = sum(map(int, a[:ncpu]))
    for m in config['metrics']:
        result['custom'][m['name']] = number(s.get('custom/' + m['name']))
    return result


def delta(a, b):
    if a is None or b is None or b < a:
        return None
    return b - a


def collect(args):
    cfg = config_load(args.config)
    script = SCRIPT + '\n' + '\n'.join('show ' + shlex.quote('custom/' + m['name']) + ' ' + shlex.quote(m['path']) for m in cfg['metrics'])
    out = Path(args.output)
    if out.exists():
        raise ValueError('Output exists; choose a new file')
    meta = {'label': args.label, 'duration_requested_s': args.duration, 'interval_s': args.interval,
            'config': cfg, 'demo': False,
            'build': adb(['shell', 'getprop ro.build.fingerprint'], args.serial).strip(),
            'kernel': adb(['shell', 'uname -r'], args.serial).strip()}
    samples = []
    start = time.monotonic()
    deadline = start + args.duration
    next_t = start
    while True:
        time.sleep(max(0, next_t - time.monotonic()))
        before = time.monotonic()
        raw = adb(['shell', script], args.serial)
        point = snapshot(raw, cfg)
        point['capture_host_ms'] = (time.monotonic() - before) * 1000
        samples.append(point)
        print(f'{point["t"] - samples[0]["t"]:.1f}s', flush=True)
        if before >= deadline:
            break
        next_t = min(deadline, max(next_t + args.interval, time.monotonic()))
    meta['duration_actual_s'] = samples[-1]['t'] - samples[0]['t']
    write_json(out, {'meta': meta, 'samples': samples})


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + '\n')


def intervals(run):
    samples = run['samples']
    if len(samples) < 2:
        raise ValueError('Need >=2 samples')
    for a, b in zip(samples, samples[1:]):
        dt = b['t'] - a['t']
        if dt <= 0:
            raise ValueError('Non-increasing device uptime; reboot or sampling error')
        yield a, b, dt


def metrics(run):
    """Return per-interval metric values; missing/reset counters omitted, not zero."""
    rows = []
    for a, b, dt in intervals(run):
        row = {'t': (a['t'] + b['t']) / 2 - run['samples'][0]['t'], 'dt': dt}
        busy, total = 0, 0
        valid_cpus = 0
        for c in a['cpu'].keys() & b['cpu'].keys():
            ds = [delta(x, y) for x, y in zip(a['cpu'][c], b['cpu'][c])]
            if None in ds or not sum(ds):
                continue
            t = sum(ds); v = t - ds[3] - ds[4]
            row[f'CPU busy/{c} (%)'] = 100 * v / t
            busy += v; total += t; valid_cpus += 1
        if total:
            row['CPU busy/aggregate (%)'] = 100 * busy / total
            row['CPU busy/equivalent cores'] = sum(v / 100 for k, v in row.items() if re.fullmatch(r'CPU busy/cpu\d+ \(%\)', k))
        row['CPU observed cores'] = valid_cpus
        for k in ('ctxt', 'intr', 'softirq'):
            d = delta(a.get(k), b.get(k))
            if d is not None:
                row[f'{k} (/s)'] = d / dt
        for k in a['idle'].keys() & b['idle'].keys():
            x, y = a['idle'][k], b['idle'][k]
            if x.get('name') != y.get('name'):
                continue
            label = f'{k} {y.get("name", "unknown")}'
            d = delta(x.get('time'), y.get('time'))
            if d is not None:
                row[f'Idle/{label} (%)'] = 100 * d / (dt * 1e6)
            d = delta(x.get('usage'), y.get('usage'))
            if d is not None:
                row[f'Idle entries/{label} (/s)'] = d / dt
        for k in a['freq'].keys() & b['freq'].keys():
            x, y = a['freq'][k], b['freq'][k]
            if x.get('cpus') != y.get('cpus'):
                continue
            cpus = str(y.get('cpus', '')).split()
            values = [row.get(f'CPU busy/cpu{c} (%)') for c in cpus]
            if values and None not in values:
                row[f'CPU busy/{k} (%)'] = sum(values)/len(values)
            if y.get('current') is not None:
                row[f'Clock sample/{k} (MHz)'] = y['current'] / 1000
            xt, yt = x.get('tis', {}), y.get('tis', {})
            if xt and xt.keys() == yt.keys():
                ds = {f: delta(xt[f], yt[f]) for f in xt}
                if None not in ds.values() and sum(ds.values()) > 0:
                    tot = sum(ds.values())
                    row[f'Clock residency mean/{k} (MHz)'] = sum(int(f) * d for f, d in ds.items()) / tot / 1000
                    for f, d in ds.items():
                        row[f'Clock residency/{k}/{int(f)/1000:g} MHz (%)'] = 100 * d / tot
        for m in run['meta']['config']['metrics']:
            k = m['name']; x = a['custom'].get(k); y = b['custom'].get(k)
            v = delta(x, y) / dt if m['kind'] == 'counter' and delta(x, y) is not None else y if m['kind'] == 'gauge' else None
            if v is not None:
                row[f'Custom/{k} ({m["unit"]})'] = v * float(m.get('scale', 1))
        rows.append(row)
    return rows


def summary(rows):
    keys = sorted(set().union(*(r.keys() for r in rows)) - {'t', 'dt'})
    duration = sum(r['dt'] for r in rows)
    result = {}
    for k in keys:
        good = [r for r in rows if k in r]
        covered = sum(r['dt'] for r in good)
        result[k] = (sum(r[k]*r['dt'] for r in good)/covered, 100*covered/duration)
    return result


def irq_rates(run):
    sums, times = {}, {}
    for a,b,dt in intervals(run):
        for k in a['irq'].keys() & b['irq'].keys():
            d = delta(a['irq'][k], b['irq'][k])
            if d is not None:
                sums[k] = sums.get(k, 0) + d
                times[k] = times.get(k, 0) + dt
    return {k: sums[k]/times[k] for k in sums}


def esc(s):
    return html.escape(str(s))


def chart(key, a, b):
    vals = [r[key] for r in a+b if key in r]
    if not vals:
        return ''
    lo, hi = min(0,min(vals)), max(vals)
    if hi == lo: hi = lo + 1
    end = max(r['t'] for r in a+b) or 1
    chunks = [f'<svg viewBox="0 0 620 170" role="img" aria-label="{esc(key)}">', '<path d="M55 10 V142 H605" fill="none" stroke="#8393a6"/>']
    for frac in (0,.5,1):
        y = 142-132*frac
        chunks.append(f'<text x="49" y="{y+4}" text-anchor="end">{lo+(hi-lo)*frac:.3g}</text><path d="M55 {y} H605" stroke="#dbe2ea"/>')
    for frac in (0,.5,1):
        x = 55+550*frac
        chunks.append(f'<text x="{x}" y="160" text-anchor="middle">{end*frac:.1f}s</text>')
    for rows,color in ((a,'#2563eb'),(b,'#c2410c')):
        groups = [[]]
        for r in rows:
            if key not in r:
                if groups[-1]: groups.append([])
                continue
            x=55+550*r['t']/end; y=142-132*(r[key]-lo)/(hi-lo)
            groups[-1].append(f'{x:.2f},{y:.2f}')
        for g in groups:
            if len(g)==1:
                x,y=g[0].split(','); chunks.append(f'<circle cx="{x}" cy="{y}" r="3" fill="{color}"/>')
            elif g: chunks.append(f'<polyline points="{" ".join(g)}" fill="none" stroke="{color}" stroke-width="2"/>')
    return ''.join(chunks)+'</svg>'


def fmt(v):
    return 'N/A' if v is None else f'{v:,.3g}'


def metric_description(key, custom_metrics=()):
    """Visible report definitions, matching the actual metric calculations."""
    definitions = {
        'CPU busy/aggregate (%)': '관측된 코어의 /proc/stat 시간을 합산한 CPU 사용률입니다. idle·iowait를 제외하며, 하드웨어 active 체류율과는 다릅니다.',
        'CPU busy/equivalent cores': '코어별 CPU 사용률을 합산해 코어 수로 환산합니다. 예: 1.5는 코어 1개를 100%, 다른 1개를 50% 사용한 양에 해당합니다.',
        'CPU observed cores': '해당 구간에서 유효한 /proc/stat 차이를 계산할 수 있었던 코어 수의 시간 가중 평균입니다. 전체 코어나 online 코어 수를 뜻하지 않습니다.',
        'ctxt (/s)': '시스템 전체의 초당 문맥 전환 횟수입니다. 실행할 스레드가 바뀐 빈도이며, 전환에 걸린 시간은 아닙니다.',
        'intr (/s)': '/proc/stat의 누적 IRQ 카운터 증가량을 경과 초로 나눈 값입니다. 인터럽트 발생 빈도이며 handler 수행 시간은 아닙니다.',
        'softirq (/s)': '/proc/stat의 누적 softirq 처리 카운터 증가량을 경과 초로 나눈 값입니다. 소프트웨어 인터럽트 처리 빈도이며 수행 시간은 아닙니다.',
    }
    if key in definitions:
        return definitions[key]
    if re.fullmatch(r'CPU busy/cpu\d+ \(%\)', key):
        return '이 코어의 /proc/stat 시간 중 idle·iowait를 제외한 비율(%)입니다. 유효 구간 길이로 가중 평균하며, 하드웨어 전원 상태를 직접 측정하지 않습니다.'
    if re.fullmatch(r'CPU busy/policy\d+ \(%\)', key):
        return '이 cpufreq policy에 속한 관측 코어들의 CPU 사용률 산술 평균입니다. policy가 물리 클러스터와 일치한다는 보장은 없습니다.'
    if key.startswith('Idle entries/'):
        return '해당 코어·idle 상태의 usage 카운터 증가량을 경과 초로 나눈 진입 횟수(/s)입니다. 머문 시간이나 체류율은 아닙니다.'
    if key.startswith('Idle/'):
        return '해당 코어·idle 상태의 누적 time(µs) 증가량을 경과 시간으로 나눈 체류율(%)입니다. 소프트웨어 기록이며, 상태 번호만으로 deep idle이나 하드웨어 진입 성공을 판정하지 않습니다.'
    if key.startswith('Clock sample/'):
        return 'scaling_cur_freq에서 구간 끝에 읽은 주파수(MHz)의 시간 가중 평균입니다. 요청·보고된 클럭이며 실제 유효 클럭이나 active 구간만의 평균은 아닙니다.'
    if key.startswith('Clock residency mean/'):
        return 'time_in_state의 주파수별 체류 비율로 가중한 평균 주파수(MHz)입니다. idle 시간도 포함하며 active 구간만의 평균은 아닙니다.'
    if key.startswith('Clock residency/'):
        return '이 policy의 time_in_state 증가량 중 표시된 주파수에 머문 비율(%)입니다. 주파수별 체류 분포이며 idle 시간도 포함합니다.'
    if key.startswith('Custom/'):
        for metric in custom_metrics:
            if key != f'Custom/{metric["name"]} ({metric["unit"]})':
                continue
            meaning = metric.get('description') or {
                'pcie_l12_residency': '설정된 PCIe L1.2 체류 지표입니다. root port·endpoint 및 노드 단위는 기기에서 검증해야 합니다.',
                'pcie_l12_entries': '설정된 PCIe L1.2 진입 지표입니다. 해당 노드가 무엇을 계수하는지 기기에서 확인해야 합니다.',
                'cluster_deep_idle': '설정된 클러스터 deep idle 지표입니다. 코어별 idle과 범위가 다를 수 있으므로 하드웨어 노드 정의를 확인해야 합니다.',
                'mif_clock': '설정된 메모리 인터페이스(MIF) 클럭 지표입니다. 도메인 범위와 원본 단위는 벤더 정의에 따릅니다.',
                'int_clock': '설정된 내부 인터커넥트(INT) 클럭 지표입니다. 도메인 범위와 원본 단위는 벤더 정의에 따릅니다.',
                'dsu_clock': '설정된 DSU 도메인의 클럭 지표입니다. 실제 도메인 범위와 원본 단위는 벤더 정의에 따릅니다.',
            }.get(metric['name'], '사용자가 설정한 벤더 숫자 노드의 지표입니다. 노드의 의미와 단위는 기기별로 확인해야 합니다.')
            calculation = ('누적값 차이 ÷ 경과 초 × scale의 구간 평균입니다.' if metric['kind'] == 'counter'
                           else '구간 끝 샘플 × scale을 구간 길이로 가중 평균한 값입니다.')
            return f'{meaning} {calculation} 출력 단위: {metric["unit"]}.'
    pmu = re.fullmatch(r'CPU \d+ / (.+)', key)
    if pmu:
        event = pmu[1]
        base = re.sub(r':(?:k|u)$', '', event)
        meaning = {
            'cpu-cycles': 'PMU가 계수한 CPU cycle 수입니다. 같은 측정 길이·이벤트 범위에서 비교해야 합니다.',
            'instructions': 'PMU가 계수한 완료(retired) 명령어 수입니다. 수행한 명령어 양을 나타내며 실행 시간은 아닙니다.',
            'stalled-cycles-backend': 'backend 정체와 관련된 cycle 이벤트입니다. 정확한 정의는 CPU별로 확인해야 하며 메모리 지연으로 단정할 수 없습니다.',
            'IPC': 'instructions ÷ cpu-cycles로 계산한 cycle당 명령어 수입니다. 두 이벤트의 PMU coverage가 모두 99% 이상일 때만 표시합니다.',
        }.get(base, '설정된 PMU 이벤트의 계수입니다. 정확한 의미와 단위는 CPU의 이벤트 정의를 확인해야 합니다.')
        if base != 'IPC':
            meaning += ' 이벤트 활성화 시간 ÷ 실제 계수 시간으로 보정한 추정 계수입니다.'
        if event.endswith(':k'):
            meaning += ' 커널 모드만 집계합니다.'
        elif event.endswith(':u'):
            meaning += ' 사용자 모드만 집계합니다.'
        return meaning
    return '이름에 표시된 단위의 구간 지표입니다. 데이터 출처와 정의를 확인한 뒤 해석하세요.'


def pmu_values(raw):
    """AOSP verbose CSV; reject duplicate rows and invalid counters."""
    result, duplicate = {}, set()
    for line in raw.splitlines():
        a = line.split(',')
        if len(a) < 11 or a[1] != 'tid' or a[3] != 'cpu' or a[5] != 'count' or a[7] != 'time_enabled' or a[9] != 'time running':
            continue
        try:
            cpu, count, enabled, running = map(int, (a[4],a[6],a[8],a[10]))
        except ValueError:
            continue
        if cpu < 0 or count < 0 or not 0 < running <= enabled:
            continue
        key = (cpu, a[0])
        if key in result:
            duplicate.add(key)
        result[key] = (count * enabled / running, 100 * running / enabled)
    for k in duplicate:
        result.pop(k, None)
    # Events are grouped by the collector, but imported data can differ.
    # IPC is shown only for nearly fully scheduled counters.
    for cpu in {k[0] for k in result}:
        for suffix in ('', ':k', ':u'):
            c = result.get((cpu,'cpu-cycles'+suffix)); i = result.get((cpu,'instructions'+suffix))
            if c and i and c[0] > 0 and min(c[1],i[1]) >= 99:
                result[(cpu,'IPC'+suffix)] = (i[0]/c[0],min(c[1],i[1]))
    return result


def compare(args):
    runs = [json.loads(Path(p).read_text()) for p in (args.enabled,args.disabled)]
    a,b = map(metrics,runs); sa,sb = map(summary,(a,b))
    if runs[0]['meta']['config'] != runs[1]['meta']['config']:
        raise ValueError('Metric configurations differ; use the same config')
    labels = [r['meta']['label'] for r in runs]
    out = Path(args.output); out.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(sa.keys() | sb.keys() | {f'Custom/{m["name"]} ({m["unit"]})' for m in runs[0]['meta']['config']['metrics']})
    def table_row(k, x, y):
        v,w = (x[0] if x else None),(y[0] if y else None)
        d = w-v if v is not None and w is not None else None
        pct = 100*d/abs(v) if d is not None and v != 0 else None
        description = metric_description(k, runs[0]['meta']['config']['metrics'])
        return f'<tr><th scope="row">{esc(k)}</th><td class="metric-description" lang="ko">{esc(description)}</td><td>{fmt(v)}</td><td>{fmt(w)}</td><td>{fmt(d)}</td><td>{fmt(pct)}</td><td>{fmt(x[1] if x else None)} / {fmt(y[1] if y else None)}</td></tr>'
    ia,ib = map(irq_rates,runs)
    irqkeys = sorted(ia.keys() | ib.keys(), key=lambda k: max(ia.get(k,0),ib.get(k,0)),reverse=True)[:30]
    css = '''body{font:15px system-ui,sans-serif;margin:0;background:#f4f7fa;color:#172638}main{max-width:1250px;margin:auto;padding:28px}h1{font-size:30px;margin-bottom:6px}h2{margin-top:35px}p{line-height:1.55}.tag{color:#a13b10;font-weight:bold}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:14px}.panel{background:white;border:1px solid #dae3ed;border-radius:10px;padding:15px;overflow:auto}svg{width:100%;height:auto;font-size:11px;fill:#536579}table{border-collapse:collapse;width:100%;background:white;font-variant-numeric:tabular-nums}th,td{padding:9px;border-bottom:1px solid #dde5ee;text-align:right}th:first-child{text-align:left}thead th{background:#e8eef5}details{margin:12px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere} .blue{color:#2563eb}.orange{color:#c2410c}'''
    def duration(r): return r['samples'][-1]['t']-r['samples'][0]['t']
    css += '.metric-description{text-align:left;min-width:280px;max-width:420px;font-size:13px;line-height:1.55;color:#526478}th.metric-description{color:#172638}'
    header = '<thead><tr><th>Metric</th><th class="metric-description">의미 / 해석</th><th>Enable</th><th>Disable</th><th>Δ</th><th>Δ %</th><th>Coverage % E / D</th></tr></thead>'
    parts = [f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>PCIe L1.2 comparison</title><style>{css}</style><main><h1>PCIe L1.2 | CPU power comparison</h1>',
             '<p class="tag">SYNTHETIC DEMO — NOT DEVICE MEASUREMENTS</p>' if any(r['meta'].get('demo') for r in runs) else '',
             f'<p><b class="blue">Enable: {esc(labels[0])}</b> · <b class="orange">Disable: {esc(labels[1])}</b><br>Actual device intervals: {duration(runs[0]):.2f}s / {duration(runs[1]):.2f}s. Delta = Disable − Enable.</p>',
             '<p>CPU busy = /proc/stat non-idle, excluding iowait; not hardware active residency. Frequency policy residency includes idle. Instant frequency is sampled, not an active-weighted clock. Idle state indices are vendor-specific. Missing/reset counters are omitted, never replaced with zero. Coverage is observed interval time. Sampling can perturb idle. These metrics alone do not establish causation.</p>',
             '<h2>Metric comparison</h2><div class="panel"><table>'+header]
    parts.extend(table_row(k,sa.get(k),sb.get(k)) for k in keys)
    parts.append('</table></div><h2>Time series</h2><p class="blue">Enable (blue) <span class="orange">/ Disable (orange)</span></p><div class="grid">')
    # Keep detailed residency available in the table, chart all other metric families.
    parts.extend(f'<div class="panel"><b>{esc(k)}</b>{chart(k,a,b)}</div>' for k in keys if not k.startswith(('Clock residency/','Idle entries/')))
    parts.append('</div><h2>Top IRQ rates (/s)</h2><div class="panel"><table><thead><tr><th>IRQ</th><th>Enable</th><th>Disable</th><th>Δ</th></tr></thead>')
    for k in irqkeys:
        x,y=ia.get(k),ib.get(k)
        parts.append(f'<tr><th>{esc(k)}</th><td>{fmt(x)}</td><td>{fmt(y)}</td><td>{fmt(y-x if None not in (x,y) else None)}</td></tr>')
    if not irqkeys: parts.append('<tr><td colspan="4">N/A: /proc/interrupts unavailable or no matching counters</td></tr>')
    parts.append('</table></div>')
    if args.pmu_enabled or args.pmu_disabled:
        pa,pb = [pmu_values(Path(p).read_text()) if p else {} for p in (args.pmu_enabled,args.pmu_disabled)]
        parts.append('<h2>PMU comparison (separate runs)</h2><p>Scaled event counts for each run; coverage = time running / time enabled. Use identical event groups and duration. IPC requires both counters at ≥99% coverage. Inspect raw warnings. PMU coverage does not mean CPU active time.</p><div class="panel"><table>'+header)
        for k in sorted(pa.keys() | pb.keys()):
            parts.append(table_row(f'CPU {k[0]} / {k[1]}',pa.get(k),pb.get(k)))
        if not pa and not pb: parts.append('<tr><td colspan="7">N/A: unrecognized or unsupported verbose CSV. See raw output below.</td></tr>')
        parts.append('</table></div>')
    for label,path in [('Enable',args.pmu_enabled),('Disable',args.pmu_disabled)]:
        if path: parts.append(f'<details open><summary>{label} PMU — separate measurement, raw output</summary><pre>{esc(Path(path).read_text())}</pre></details>')
    parts.append('<details><summary>Metadata and metric definitions</summary><pre>'+esc(json.dumps([r['meta'] for r in runs],indent=2))+'</pre></details></main></html>')
    out.write_text(''.join(parts))
    with out.with_suffix('.csv').open('w',newline='') as f:
        w=csv.writer(f); w.writerow(['metric','enable','disable','delta','enable_coverage_pct','disable_coverage_pct'])
        for k in keys:
            x,y=sa.get(k),sb.get(k); v,z=x[0] if x else None,y[0] if y else None
            w.writerow([k,v,z,z-v if None not in (v,z) else None,x[1] if x else None,y[1] if y else None])
    print(out)


def pmu(args):
    # Separate experiment by design: PMU can alter the idle behavior being studied.
    cmd = ['shell', 'simpleperf', 'stat', '-a', '--per-core', '--csv', '--verbose', '--group', args.events, '--duration', str(args.duration)]
    if not re.fullmatch(r'[A-Za-z0-9_,:.-]+', args.events):
        raise ValueError('Invalid event list')
    full = ['adb'] + (['-s', args.serial] if args.serial else []) + cmd
    p = subprocess.run(full, text=True, capture_output=True, timeout=args.duration+30)
    out = Path(args.output); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(p.stdout+'\n'+p.stderr)
    if p.returncode: raise RuntimeError(f'simpleperf failed; see {out}')
    print(out)


def demo(args):
    root=Path(args.output); root.mkdir(parents=True,exist_ok=True)
    for label,busy in [('enable',20),('disable',30)]:
        samples=[]
        for i in range(61):
            samples.append({'t':100+i,'cpu':{'cpu0':[i*busy,0,0,i*(100-busy),0,0,0,0]},'idle':{'cpu0/state0':{'name':'WFI','time':i*100000,'usage':i*10},'cpu0/state1':{'name':'deep-demo','time':i*(90-busy)*10000,'usage':i*4}},'freq':{'policy0':{'cpus':'0','current':800000 if i%2 else 1200000,'tis':{'800000':i*(100-busy),'1200000':i*busy}}},'irq':{'10 demo-camera':i*30},'ctxt':i*100,'intr':i*30,'softirq':i*40,'custom':{}})
        write_json(root/f'{label}.json',{'meta':{'label':label,'demo':True,'config':{'metrics':[]}},'samples':samples})
    compare(argparse.Namespace(enabled=root/'enable.json',disabled=root/'disable.json',output=root/'report.html',pmu_enabled=None,pmu_disabled=None))


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='command',required=True)
    c=sub.add_parser('collect'); c.add_argument('--label',required=True); c.add_argument('--output',required=True); c.add_argument('--duration',type=float,default=60); c.add_argument('--interval',type=float,default=1); c.add_argument('--serial'); c.add_argument('--config'); c.set_defaults(func=collect)
    c=sub.add_parser('compare'); c.add_argument('--enabled',required=True); c.add_argument('--disabled',required=True); c.add_argument('--output',default='report.html'); c.add_argument('--pmu-enabled'); c.add_argument('--pmu-disabled'); c.set_defaults(func=compare)
    c=sub.add_parser('pmu'); c.add_argument('--duration',type=int,default=60); c.add_argument('--events',default='cpu-cycles,instructions'); c.add_argument('--serial'); c.add_argument('--output',required=True); c.set_defaults(func=pmu)
    c=sub.add_parser('demo'); c.add_argument('--output',default='demo'); c.set_defaults(func=demo)
    import idle_timeline
    c=sub.add_parser('idle-report', help='Per-core timing diagram from Perfetto idle-event CSVs')
    c.add_argument('--enabled',required=True); c.add_argument('--disabled',required=True)
    c.add_argument('--state-map-enabled'); c.add_argument('--state-map-disabled')
    c.add_argument('--cpus', help='All expected CPU numbers, e.g. 0,1,2,3; absent events remain unknown')
    c.add_argument('--output',default='results/idle-report.html'); c.set_defaults(func=idle_timeline.report)
    c=sub.add_parser('idle-demo', help='Synthetic per-core idle timing diagram (no device required)')
    c.add_argument('--output',default='demo/idle-report.html'); c.set_defaults(func=lambda args: idle_timeline.demo(args.output))
    from pcie_trace import collector as trace_collector, report as trace_report, demo as trace_demo
    c=sub.add_parser('trace-capture', help='Record Perfetto CPU power factors and optional vendor nodes')
    c.add_argument('--label',required=True); c.add_argument('--output',required=True)
    c.add_argument('--duration',type=float,default=60); c.add_argument('--serial')
    c.add_argument('--vendor-config'); c.add_argument('--vendor-interval',type=float,default=1)
    c.add_argument('--detail',action='store_true',help='Also record workqueues and high-resolution timer callbacks')
    c.add_argument('--pmu',action='store_true',help='Also request sampled PMU cycles/instructions (can perturb idle)')
    c.set_defaults(func=trace_collector.capture)
    c=sub.add_parser('trace-report', help='Analyze native Perfetto traces into synchronized factor timelines')
    c.add_argument('--enabled',required=True,help='Capture directory or native Perfetto trace')
    c.add_argument('--disabled',help='Optional second capture directory or trace')
    c.add_argument('--trace-processor',help='Path to official current Perfetto Trace Processor')
    c.add_argument('--state-map-enabled'); c.add_argument('--state-map-disabled')
    c.add_argument('--top-threads',type=int,default=8); c.add_argument('--bin-ms',type=float,default=100)
    c.add_argument('--analysis-timeout',type=float,default=300)
    c.add_argument('--output',default='results/power-report.html'); c.set_defaults(func=trace_report.report)
    c=sub.add_parser('trace-demo',help='Synthetic synchronized CPU power-factor timing diagrams')
    c.add_argument('--output',default='demo/power-report.html'); c.set_defaults(func=lambda args: trace_demo.demo(args.output))
    args=p.parse_args()
    try:
        for key in ('duration','interval'):
            if hasattr(args,key) and (not math.isfinite(getattr(args,key)) or getattr(args,key)<=0): raise ValueError(f'{key} must be positive and finite')
        args.func(args)
    except (OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as e:
        p.exit(1,f'Error: {e}\n')

if __name__=='__main__': main()
