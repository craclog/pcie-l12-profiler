"""Per-core CPU idle transition reports from Perfetto counter exports."""
import csv
import html
import json
import re
from pathlib import Path

COLUMNS = {'ts', 'cpu', 'state', 'trace_start_ns', 'trace_end_ns', 'data_loss'}


def load_events(path):
    """Preserve integer timestamps until subtracting the trace start."""
    events, bounds = {}, None
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not COLUMNS.issubset(reader.fieldnames or []):
            raise ValueError('Idle CSV must come from perfetto/idle-events.sql; missing columns')
        for line, row in enumerate(reader, 2):
            try:
                ts, cpu, state, start, end, lost = (int(row[k]) for k in
                    ('ts', 'cpu', 'state', 'trace_start_ns', 'trace_end_ns', 'data_loss'))
            except (ValueError, TypeError) as exc:
                raise ValueError(f'Invalid integer in idle CSV line {line}') from exc
            if lost != 0:
                raise ValueError('Trace reports data loss; re-record before drawing idle transitions')
            if not 0 <= start <= ts <= end or end <= start or cpu < 0:
                raise ValueError(f'Invalid trace bounds or CPU at line {line}')
            if bounds is not None and bounds != (start, end):
                raise ValueError('Mixed trace bounds; export one trace per CSV')
            bounds = (start, end)
            state = -1 if state == 4294967295 else state
            if not -1 <= state < 4294967295:
                raise ValueError(f'Invalid idle state at line {line}')
            points = events.setdefault(cpu, {})
            if ts in points and points[ts] != state:
                raise ValueError(f'Ambiguous simultaneous CPU {cpu} transitions at {ts}')
            points[ts] = state
    if not events:
        raise ValueError('No cpu_idle events; check event support, permissions and recording config')
    start, end = bounds
    duration = (end - start) / 1e6
    lanes = {}
    for cpu, points in sorted(events.items()):
        spans = []
        points = sorted(points.items())
        if points[0][0] > start:
            spans.append([0, (points[0][0] - start) / 1e6, None])
        for i, (ts, state) in enumerate(points):
            stop = points[i + 1][0] if i + 1 < len(points) else end
            if stop > ts:
                spans.append([(ts - start) / 1e6, (stop - start) / 1e6, state])
        lanes[str(cpu)] = spans
    return {'duration_ms': duration, 'lanes': lanes, 'names': {}}


def state_map(path):
    """State identities and deep labels must be verified for each image/CPU."""
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise ValueError('State map must be an object keyed by cpuN')
    result = {}
    for cpu, states in data.items():
        if not re.fullmatch(r'cpu\d+', cpu) or not isinstance(states, dict):
            raise ValueError('State map keys must be cpuN objects')
        result[cpu[3:]] = {}
        for state, info in states.items():
            if not re.fullmatch(r'\d+', state) or not isinstance(info, dict):
                raise ValueError('State map entries must be nonnegative state numbers')
            if not isinstance(info.get('name'), str) or not isinstance(info.get('deep', False), bool):
                raise ValueError('Each state needs a name string and optional deep boolean')
            result[cpu[3:]][str(int(state))] = {'name': info['name'], 'deep': info.get('deep', False)}
    return result


def summarize(run, cpu):
    spans = run['lanes'][str(cpu)]
    names = run['names'].get(str(cpu), {})
    has_deep = any(info['deep'] for info in names.values())
    totals = {'not_idle_ms': 0, 'idle_ms': 0, 'unknown_ms': 0,
              'deep_ms': 0 if has_deep else None, 'deep_entries': 0 if has_deep else None}
    for start, end, state in spans:
        duration = end - start
        if state is None:
            totals['unknown_ms'] += duration
        elif state == -1:
            totals['not_idle_ms'] += duration
        else:
            totals['idle_ms'] += duration
            if has_deep and names.get(str(state), {}).get('deep'):
                totals['deep_ms'] += duration
                totals['deep_entries'] += 1
    return totals


def write_report(runs, output, cpus=(), synthetic=False):
    output = Path(output)
    if output.suffix.lower() not in ('.html', '.htm'):
        raise ValueError('Idle report output must end in .html or .htm')
    cores = set(cpus)
    for run in runs:
        cores.update(map(int, run['lanes']))
        cores.update(map(int, run['names']))
    cores = sorted(cores)
    rows = []
    for cpu in cores:
        for run in runs:
            run['lanes'].setdefault(str(cpu), [[0, run['duration_ms'], None]])
            stats = summarize(run, cpu)
            rows.append({'cpu': cpu, 'image': run['label'], 'duration_ms': run['duration_ms'], **stats})
    table = []
    for row in rows:
        def ms(key):
            return 'N/A' if row[key] is None else f'{row[key]:,.3f}'
        table.append(f'<tr><th>CPU {row["cpu"]}</th><td>{html.escape(row["image"])}</td>'
                     f'<td>{ms("not_idle_ms")}</td><td>{ms("idle_ms")}</td>'
                     f'<td>{ms("deep_ms")}</td><td>{row["deep_entries"] if row["deep_entries"] is not None else "N/A"}</td>'
                     f'<td>{ms("unknown_ms")}</td></tr>')
    payload = json.dumps({'runs': runs, 'cpus': cores}, ensure_ascii=True).replace('<', '\\u003c')
    banner = '<p class="demo">SYNTHETIC DEMO — NOT DEVICE MEASUREMENTS</p>' if synthetic else ''
    text = PAGE.replace('__DATA__', payload).replace('__BANNER__', banner).replace('__TABLE__', ''.join(table))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding='utf-8')
    with output.with_suffix('.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(output)


def report(args):
    inputs = [args.enabled, args.disabled, args.state_map_enabled, args.state_map_disabled]
    out = Path(args.output).resolve()
    if any(Path(p).resolve() in (out, out.with_suffix('.csv')) for p in inputs if p):
        raise ValueError('Report output would overwrite an input; choose another output path')
    runs = []
    for label, path, mapping in [('Enable', args.enabled, args.state_map_enabled),
                                 ('Disable', args.disabled, args.state_map_disabled)]:
        run = load_events(path)
        run.update(label=label, names=state_map(mapping))
        runs.append(run)
    cores = []
    if args.cpus:
        if not re.fullmatch(r'\d+(,\d+)*', args.cpus):
            raise ValueError('--cpus must be comma-separated core numbers, e.g. 0,1,2,3')
        cores = list(map(int, args.cpus.split(',')))
    write_report(runs, args.output, cores)


def demo(output):
    runs = []
    for label, deep_start in [('Enable', 3), ('Disable', 7)]:
        lanes, names = {}, {}
        for cpu in range(4):
            spans = [[0, cpu * 0.2 + 0.1, None]]
            for i in range(100):
                start = i * 10 + cpu * 0.2 + 0.1
                if start >= 1000:
                    break
                spans.extend([[start, min(start + 1, 1000), -1],
                              [min(start + 1, 1000), min(start + deep_start, 1000), 0],
                              [min(start + deep_start, 1000), min(start + 10, 1000), 1]])
            lanes[str(cpu)] = [s for s in spans if s[1] > s[0]]
            names[str(cpu)] = {'0': {'name': 'WFI-demo', 'deep': False},
                               '1': {'name': 'deep-demo (synthetic mapping)', 'deep': True}}
        runs.append({'label': label, 'duration_ms': 1000, 'lanes': lanes, 'names': names})
    write_report(runs, output, synthetic=True)


PAGE = r'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>CPU idle timing diagram | PCIe L1.2</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f4f7fa;color:#172638;font:15px system-ui,sans-serif}main{max-width:1320px;margin:auto;padding:28px}h1{font-size:29px;margin:6px 0}h2{font-size:20px;margin-top:32px}p{line-height:1.55;max-width:1050px}.eyebrow{color:#526478;font-size:12px;letter-spacing:.12em}.demo{color:#a13b10;font-weight:700}.panel{border:1px solid #dae3ed;border-radius:10px;background:white;padding:18px;margin:18px 0;overflow:auto}.controls{display:flex;gap:10px;align-items:end;flex-wrap:wrap}label{font-size:13px}input[type=number]{display:block;width:140px;padding:8px;border:1px solid #b7c6d6;border-radius:5px}button{padding:8px 12px;border:1px solid #b7c6d6;background:#fff;color:#172638;border-radius:5px;cursor:pointer}button:hover{background:#eef3f8}button:focus-visible,input:focus-visible{outline:2px solid #2563eb;outline-offset:2px}canvas{display:block;width:100%;min-width:620px;touch-action:pan-y}#detail{min-height:52px;margin:0;border-top:1px solid #dae3ed;padding-top:14px;font:13px ui-monospace,monospace;white-space:pre-wrap}.legend{display:flex;gap:18px;flex-wrap:wrap;color:#526478;font-size:13px;margin:14px 0}.swatch{display:inline-block;width:12px;height:12px;margin-right:5px;vertical-align:-1px}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{padding:10px;border-bottom:1px solid #dde5ee;text-align:right;white-space:nowrap}th:first-child,td:nth-child(2){text-align:left}thead th{font-size:12px;background:#eef3f8}#window{font:13px ui-monospace,monospace;color:#526478}summary{cursor:pointer}li{line-height:1.7}code{background:#e8eef5;padding:2px 4px}#error{color:#a13b10;font-size:13px;min-height:20px}
</style>
<main><div class="eyebrow">PCIE L1.2 / EVENT TRACE</div><h1>CPU idle timing diagram</h1>__BANNER__
<p>Each CPU has two lanes: L1.2 Enable and Disable. Blocks follow recorded <code>power/cpu_idle</code> transitions, with time relative to each trace start. The two recordings are independent experiments, aligned at elapsed time zero.</p>
<p>State numbers are driver-specific. A state is marked <b>Deep</b> only when your per-image state map explicitly identifies it. Kernel idle requests do not prove hardware core, cluster or rail power state.</p>
<div class="panel"><div class="controls">
<label>Start (ms)<input id="start" type="number" min="0" step="any" value="0"></label>
<label>End (ms)<input id="end" type="number" min="0" step="any"></label>
<button id="apply">Apply</button><button id="in">Zoom in</button><button id="out">Zoom out</button><button id="prev">← Earlier</button><button id="next">Later →</button><button id="reset">Full trace</button>
</div><div id="error" role="status"></div><div class="legend"><span><i class="swatch" style="background:#526478"></i>Not idle</span><span><i class="swatch" style="background:#38a8a4"></i>Idle state 0</span><span><i class="swatch" style="background:#4a88cf"></i>Other idle states (colors vary)</span><span><i class="swatch" style="background:#7c3aed"></i>Verified mapping: Deep</span><span><i class="swatch" style="background:#e2e8f0"></i>Unknown / no event yet</span></div>
<p id="window"></p><canvas id="timeline" role="img" aria-label="Per-core CPU idle transition timing diagram. The table below provides full-recording totals."></canvas>
<p id="detail" aria-live="polite">Hover or click a block for state, entry time and interval duration. Use the time window controls to inspect short idle bursts.</p></div>
<h2>Full-recording totals</h2><p>Times are milliseconds within each recording window. Deep entries count recorded entries with positive visible duration. N/A means no deep state is mapped for this core. The final state continues only to the trace boundary; its exit time is unknown.</p>
<div class="panel"><table><thead><tr><th>Core</th><th>Image</th><th>Not idle (ms)</th><th>All idle (ms)</th><th>Deep (ms)</th><th>Deep entries</th><th>Unknown (ms)</th></tr></thead><tbody>__TABLE__</tbody></table></div>
<details class="panel"><summary>How to interpret this diagram</summary><ul>
<li>The left edge is unknown until the first idle event. A core without any events is unknown, including when explicitly added with <code>--cpus</code>. Unknown does not mean offline.</li>
<li>Not idle means the kernel emitted an idle exit; it does not identify a running thread. State 0 is an idle entry; exit values -1 and 4294967295 mean not idle.</li>
<li>Intervals extend from one recorded transition to the next. This assumes a complete, continuous event stream and no untracked CPU hotplug or suspend discontinuity. Trace Processor loss counters must be zero; zero is not proof that every hardware transition was observed.</li>
<li>At a wide zoom, events narrower than one screen pixel cannot be resolved. Zoom in for timing; block width at that scale is not a residency measurement. Totals use timestamps, not pixels.</li>
<li>Tracing and USB activity can change idle behavior. Measure external current in a separate baseline pass. Use vendor hardware residency counters to confirm physical deep idle.</li>
</ul></details></main>
<script id="trace-data" type="application/json">__DATA__</script>
<script>
'use strict';
(() => {
const data=JSON.parse(document.getElementById('trace-data').textContent);
const canvas=document.getElementById('timeline'),ctx=canvas.getContext('2d');
const startInput=document.getElementById('start'),endInput=document.getElementById('end');
const maximum=Math.max(...data.runs.map(r=>r.duration_ms)),left=118,top=36,row=30;
let begin=0,finish=maximum,width=1000;
endInput.value=maximum;
const tracks=[];
for(const cpu of data.cpus)for(const run of data.runs)tracks.push({cpu,run,spans:run.lanes[String(cpu)]});
function info(track,state){return (track.run.names[String(track.cpu)]||{})[String(state)]||{};}
function color(track,state){if(state===null)return '#e2e8f0';if(state===-1)return '#526478';if(info(track,state).deep)return '#7c3aed';return ['#38a8a4','#4a88cf','#a584c4','#ba8d40'][state%4];}
function stateName(track,state){if(state===null)return 'Unknown';if(state===-1)return 'Not idle';const item=info(track,state);return `state${state}${item.name?' · '+item.name:''}${item.deep?' · Deep (mapped)':''}`;}
function firstSpan(spans,time){let lo=0,hi=spans.length;while(lo<hi){const mid=(lo+hi)>>>1;if(spans[mid][1]<=time)lo=mid+1;else hi=mid;}return lo;}
function setWindow(a,b){if(!Number.isFinite(a)||!Number.isFinite(b)||a<0||b>maximum||b<=a){document.getElementById('error').textContent=`Enter 0 ≤ start < end ≤ ${maximum} ms.`;return;}begin=a;finish=b;startInput.value=Number(a.toFixed(6));endInput.value=Number(b.toFixed(6));document.getElementById('error').textContent='';draw();}
function fit(a,b){let span=Math.min(maximum,Math.max(0.000001,b-a));a=Math.max(0,Math.min(maximum-span,a));setWindow(a,a+span);}
function draw(){width=Math.max(620,canvas.parentElement.clientWidth-36);const height=top+tracks.length*row+28,scale=window.devicePixelRatio||1;canvas.width=width*scale;canvas.height=height*scale;canvas.style.height=height+'px';ctx.setTransform(scale,0,0,scale,0,0);ctx.fillStyle='#fff';ctx.fillRect(0,0,width,height);const plot=width-left-16;const x=t=>left+(t-begin)/(finish-begin)*plot;
for(let i=0;i<=5;i++){const t=begin+(finish-begin)*i/5,at=x(t);ctx.strokeStyle='#e6edf4';ctx.beginPath();ctx.moveTo(at,top-6);ctx.lineTo(at,height-20);ctx.stroke();ctx.fillStyle='#526478';ctx.font='11px ui-monospace,monospace';ctx.textAlign=i===5?'right':i===0?'left':'center';ctx.fillText(t.toFixed(finish-begin<1?5:3)+' ms',at,18);}
tracks.forEach((track,i)=>{const y=top+i*row;ctx.textAlign='left';ctx.fillStyle='#172638';ctx.font='12px system-ui,sans-serif';ctx.fillText(`CPU ${track.cpu}  ${track.run.label}`,2,y+17);ctx.fillStyle='#f7f9fc';ctx.fillRect(left,y,plot,22);for(let j=firstSpan(track.spans,begin);j<track.spans.length;j++){const s=track.spans[j];if(s[0]>=finish)break;const a=x(Math.max(begin,s[0])),b=x(Math.min(finish,s[1]));ctx.fillStyle=color(track,s[2]);ctx.fillRect(a,y,Math.min(plot-(a-left),Math.max(0.5,b-a)),22);if(b-a>85){ctx.save();ctx.beginPath();ctx.rect(a,y,b-a,22);ctx.clip();ctx.fillStyle=s[2]===null?'#526478':'white';ctx.font='11px system-ui,sans-serif';ctx.fillText(stateName(track,s[2]),a+5,y+15);ctx.restore();}}if(track.run.duration_ms<finish){const a=x(Math.max(begin,track.run.duration_ms));ctx.fillStyle='#fff';ctx.fillRect(a,y,Math.max(0,width-16-a),22);ctx.fillStyle='#7a8898';ctx.fillText('Outside recording',a+4,y+15);}});
document.getElementById('window').textContent=`Window ${begin.toFixed(3)} – ${finish.toFixed(3)} ms · ${(finish-begin).toFixed(3)} ms wide. Enable: ${data.runs[0].duration_ms.toFixed(3)} ms / Disable: ${data.runs[1].duration_ms.toFixed(3)} ms.`;}
function inspect(event){const box=canvas.getBoundingClientRect(),px=(event.clientX-box.left)*width/box.width,py=(event.clientY-box.top)*(top+tracks.length*row+28)/box.height;const index=Math.floor((py-top)/row);if(px<left||px>width-16||index<0||index>=tracks.length)return;const time=begin+(px-left)/(width-left-16)*(finish-begin),track=tracks[index];const s=track.spans[firstSpan(track.spans,time)];if(!s||time<s[0]){document.getElementById('detail').textContent='Outside this recording.';return;}const boundary=s[1]===track.run.duration_ms?' · reaches trace boundary; exit unknown':'';document.getElementById('detail').textContent=`CPU ${track.cpu} / ${track.run.label} / ${stateName(track,s[2])}\n${s[0].toFixed(6)} – ${s[1].toFixed(6)} ms · duration ${(s[1]-s[0]).toFixed(6)} ms${boundary}`;}
canvas.addEventListener('mousemove',inspect);canvas.addEventListener('click',inspect);document.getElementById('apply').onclick=()=>setWindow(Number(startInput.value),Number(endInput.value));for(const input of [startInput,endInput])input.addEventListener('keydown',e=>{if(e.key==='Enter')document.getElementById('apply').click();});document.getElementById('in').onclick=()=>{const q=(finish-begin)/4;fit(begin+q,finish-q);};document.getElementById('out').onclick=()=>{const q=(finish-begin)/2;fit(begin-q,finish+q);};document.getElementById('prev').onclick=()=>fit(begin-(finish-begin)*.8,finish-(finish-begin)*.8);document.getElementById('next').onclick=()=>fit(begin+(finish-begin)*.8,finish+(finish-begin)*.8);document.getElementById('reset').onclick=()=>setWindow(0,maximum);window.addEventListener('resize',draw);draw();
})();
</script></html>'''
