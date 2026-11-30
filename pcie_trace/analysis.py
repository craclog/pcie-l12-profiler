"""Turn one Perfetto trace into explicit, time-aligned report tracks."""
import bisect
import csv
import io
import json
import math
import shutil
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

from idle_timeline import state_map
from .queries import QUERIES


def null(value):
    return None if value in (None, '', '[NULL]') else value


def integer(value):
    return int(value) if null(value) is not None else None


def number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError('Non-finite numeric trace value')
    return value


def extract(trace, processor=None, timeout=300):
    processor = processor or shutil.which('trace_processor') or shutil.which('trace_processor_shell')
    if not processor:
        raise RuntimeError('Install the official Perfetto Trace Processor and pass --trace-processor PATH; see docs/power-timeline.md')
    sql = '\n'.join("SELECT '%s' AS section,q.* FROM (%s) q;" % (key, query)
                    for key, query in QUERIES.items())
    with tempfile.TemporaryDirectory(prefix='pcie-trace-sql-') as directory:
        path = Path(directory)/'export.sql'
        path.write_text(sql, encoding='utf-8')
        command = [str(processor), 'query', '--format', 'csv', '--max-rows', '0', '--max-bytes', '0',
                   '-f', str(path), str(trace)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('Trace Processor failed. Use the current official CLI. ' + result.stderr[-2000:])
    tables = {key: [] for key in QUERIES}
    header = None
    for row in csv.reader(io.StringIO(result.stdout)):
        if not row:
            continue
        if row[0] == 'section':
            header = row
            continue
        if header is None or len(header) != len(row) or row[0] not in tables:
            raise ValueError('Unexpected Trace Processor CSV output; refusing a truncated or incompatible export')
        tables[row[0]].append(dict(zip(header[1:], row[1:])))
    if len(tables['bounds']) != 1:
        raise ValueError('Trace Processor did not export one trace time range')
    return tables


def track(key, label, group, kind='state', unit='', note=''):
    return {'id': key, 'label': label, 'group': group, 'kind': kind, 'unit': unit,
            'note': note, 'segments': [], 'points': []}


def clip_interval(ts, dur, start, end):
    # Open slices end at the observation boundary, not at a fabricated exit.
    stop = end if dur == -1 else ts + dur
    a, b = max(start, ts), min(end, stop)
    if b <= a:
        return None
    return [(a - start)/1e6, (b - start)/1e6]


def counter_segments(points, duration, max_gap=None, extend=False):
    result = []
    points = sorted(points)
    # At equal timestamps keep the last recorded value, as in a counter track.
    ordered = {}
    for ts, value, detail in points:
        ordered[ts] = (value, detail)
    items = sorted(ordered.items())
    for i, (ts, (value, detail)) in enumerate(items):
        stop = items[i+1][0] if i+1 < len(items) else duration if extend else ts
        if max_gap is not None:
            stop = min(stop, ts + max_gap)
        if stop > ts:
            result.append([ts, stop, value, detail])
    return result


def add_external_current(run, path, max_gap=1000):
    item = track('external/current', 'External CPU rail current', 'Power', 'series', 'mA',
                 'Independent instrument. trace_time_ms must already be synchronized to this trace; no clock offset is guessed.')
    points, previous = [], None
    with Path(path).open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not {'trace_time_ms', 'current_ma'}.issubset(reader.fieldnames or []):
            raise ValueError('Current CSV needs trace_time_ms,current_ma columns already aligned to the trace')
        for row in reader:
            ts, value = number(row['trace_time_ms']), number(row['current_ma'])
            if previous is not None and ts <= previous:
                raise ValueError('Current CSV timestamps must strictly increase')
            previous = ts
            if 0 <= ts <= run['duration_ms']:
                points.append((ts, value, 'External CPU rail measurement; sample at %.6f ms' % ts))
    if not points:
        raise ValueError('No external current samples inside trace bounds; check trace_time_ms alignment')
    item['points'] = [[t, value, detail] for t, value, detail in points]
    item['segments'] = counter_segments(points, run['duration_ms'], max_gap=max_gap)
    run['tracks'].append(item)


def add_vendor(run, tables, metadata, samples):
    if not samples:
        return
    clocks = [(integer(c['clock_value']), integer(c['ts'])) for c in tables['clocks']]
    if not clocks:
        run['warnings'].append('Vendor samples omitted: no BOOTTIME clock snapshot to align device uptime. No host-time alignment was guessed.')
        return
    clocks.sort()
    values = [p[0] for p in clocks]
    origin = run['trace_start_ns']
    period = metadata.get('vendor_interval_s', 1) * 1000
    for metric in metadata.get('vendor_config', {}).get('metrics', []):
        unit = metric['unit']
        item = track('vendor/' + metric['name'], metric['name'], 'Vendor', 'series', unit,
                     'Read-only scalar polling; /proc/uptime has ~10 ms resolution plus ADB read skew. ' +
                     ('Interval mean rate, not an instantaneous event.' if metric['kind'] == 'counter' else 'Sampled gauge, held only to next sample (max two polling intervals).'))
        points = []
        previous = None
        for sample in samples:
            value = sample['values'].get(metric['name'])
            stamp = (sample['before_ns'] + sample['after_ns'])//2
            j = max(0, bisect.bisect_right(values, stamp)-1)
            device, trace_ts = clocks[j]
            time_ms = (stamp + trace_ts - device - origin)/1e6
            value = number(value) if value is not None else None
            if metric['kind'] == 'counter':
                if previous is not None and value is not None and previous[1] is not None:
                    a, old = previous
                    if 0 <= a < time_ms <= run['duration_ms'] and value >= old and time_ms-a <= period*2:
                        rate = (value-old)/((time_ms-a)/1000)*float(metric.get('scale', 1))
                        item['segments'].append([a, time_ms, rate, 'Counter delta / device elapsed time'])
                previous = (time_ms, value)
            elif 0 <= time_ms <= run['duration_ms']:
                points.append((time_ms, None if value is None else value*float(metric.get('scale', 1)),
                               'Device uptime sample; read span %.3f ms' % ((sample['after_ns']-sample['before_ns'])/1e6)))
        if metric['kind'] == 'gauge':
            # Missing reads interrupt holding; they are not replaced by zero.
            item['segments'] = [s for s in counter_segments(points, run['duration_ms'], max_gap=period*2) if s[2] is not None]
            item['points'] = [[t,v,d] for t,v,d in points if v is not None]
        run['tracks'].append(item)


def build(tables, label, mapping=None, metadata=None, vendor=None, top_threads=8):
    metadata = metadata or {}
    mapping = mapping or {}
    bounds = tables['bounds'][0]
    start, end = integer(bounds['start_ts']), integer(bounds['end_ts'])
    if end <= start:
        raise ValueError('Trace has no positive recording interval')
    losses = [s for s in tables['stats'] if s['severity'] == 'data_loss' and number(s['value']) > 0]
    if losses:
        raise ValueError('Trace reports data loss: ' + ', '.join(s['name'] for s in losses) + '; increase buffers or reduce event volume and re-record')
    run = {'label': label, 'duration_ms': (end-start)/1e6, 'trace_start_ns': start,
           'tracks': [], 'warnings': [], 'synthetic': False, 'metadata': metadata}
    run['warnings'] += ['Trace Processor: %s=%s' % (s['name'], s['value']) for s in tables['stats'] if s['severity'] == 'error']
    if metadata.get('unavailable_events'):
        run['warnings'].append('Unavailable ftrace events: ' + ', '.join(metadata['unavailable_events']))
    if metadata.get('vendor_errors'):
        run['warnings'].append('Vendor sample read failures: %d; inspect capture.json' % len(metadata['vendor_errors']))
    if metadata.get('pmu'):
        run['warnings'].append('PMU sampling was enabled; this can perturb CPU clocks and idle. Imported PMU counters are raw sampled counters, not validated IPC.')
    cpus = set(metadata.get('cpus', []))
    cpus.update(integer(row['cpu']) for row in tables['cpus'] if null(row['cpu']) is not None)
    cpus.update(integer(row['cpu']) for row in tables['sched'] if null(row['cpu']) is not None)
    cpus.update(integer(row['cpu']) for row in tables['counters'] if null(row['cpu']) is not None)
    if not cpus:
        raise ValueError('No CPU tracks found; verify the recording includes CPU scheduling or idle/frequency events')
    tracks = {}

    def get(key, title, group, kind='state', unit='', note=''):
        if key not in tracks:
            tracks[key] = track(key, title, group, kind, unit, note)
        return tracks[key]

    for cpu in sorted(cpus):
        group = 'CPU %d' % cpu
        get('cpu/%d/idle' % cpu, 'Idle state', group, note='Kernel idle entry/exit requests; not proof of hardware residency. Initial state is unknown; last state extends only to trace boundary.')
        get('cpu/%d/frequency' % cpu, 'CPU frequency', group, 'series', 'MHz', 'Requested/reported CPU clock, including idle. Not active-only effective frequency.')
        get('cpu/%d/sched' % cpu, 'Scheduled thread', group, note='Scheduler ownership includes IRQ execution. Do not add IRQ time to task time.')
        get('cpu/%d/irq' % cpu, 'IRQ / softirq', group, note='Recorded handler duration, including nesting. No events does not prove zero IRQ activity.')
        get('cpu/%d/wake' % cpu, 'Wakeup / migration', group, 'event', note='Lane CPU is the emitting CPU; destination CPU is in event details.')
    counters = defaultdict(list)
    for row in tables['counters']:
        counters[row['track_id']].append(row)
    for rows in counters.values():
        row = rows[0]
        name, typ = null(row['name']) or 'Unnamed counter', null(row['type']) or ''
        cpu = integer(row['cpu'])
        points = []
        if name == 'cpuidle' and cpu is not None:
            item = tracks['cpu/%d/idle' % cpu]
            for r in rows:
                state = int(number(r['value']))
                if state in (-1, 4294967295):
                    code, title = 'active', 'Not idle'
                else:
                    state_info = mapping.get(str(cpu), {}).get(str(state), {})
                    code = 'deep' if state_info.get('deep') else 'idle%d' % state
                    title = 'state%d %s%s' % (state, state_info.get('name', ''), ' [Deep: verified map]' if code == 'deep' else '')
                points.append(((integer(r['ts'])-start)/1e6, code, title))
            item['segments'].extend(counter_segments(points, run['duration_ms'], extend=True))
            continue
        factor, unit = 1, null(row['unit']) or 'raw'
        if name == 'cpufreq' and cpu is not None:
            item, factor = tracks['cpu/%d/frequency' % cpu], .001
        else:
            key = 'counter/%s/%s/%s' % (typ, name, cpu)
            group = 'Counters'
            if typ == 'power_rails' or name.startswith('power.rails.'):
                group, unit = 'Power', 'µJ'
            elif 'battery' in typ or name.startswith('batt.'):
                group = 'Power'
                if name.endswith('current_ua') or name.endswith('current.avg_ua'):
                    factor, unit = .001, 'mA (battery)'
                elif name.endswith('voltage_uv'):
                    factor, unit = .001, 'mV (battery)'
                elif name.endswith('power_mw'):
                    unit = 'mW (battery)'
                name = 'Battery / ' + name
            elif 'thermal' in typ or 'thermal' in name.lower() or 'temperature' in name.lower():
                group = 'Thermal'
                if typ == 'thermal_temperature':
                    factor,unit = .001,'°C'
            elif 'freq' in name.lower() or 'freq' in typ or 'clock' in typ:
                group = 'Frequency / limits'
            elif 'perf' in typ:
                group = 'PMU (sampled)'
            if cpu is not None and group != 'PMU (sampled)':
                group = 'CPU %d' % cpu
                if 'freq' in typ:
                    factor, unit = .001, 'MHz'
            item = get(key, name, group, 'series', unit,
                       'Trace counter; native unit retained unless an explicit source unit is known. Battery values are whole-device, not CPU rail current.')
        for r in rows:
            t = (integer(r['ts'])-start)/1e6
            if 0 <= t <= run['duration_ms']:
                points.append((t, number(r['value'])*factor, name))
        # Ftrace CPU frequency events are persistent; sampled counters never
        # carry their final observation through an unobserved tail.
        persistent = name == 'cpufreq' or 'frequency_limit' in typ
        item['segments'].extend(counter_segments(points, run['duration_ms'],
                                                max_gap=None if persistent else 2000,extend=persistent))
        item['points'].extend([[t,v,d] for t,v,d in points])
        if typ == 'power_rails' or name.startswith('power.rails.'):
            power = get(item['id'] + '/power', name + ' / interval power', 'Power', 'series', 'mW',
                        'ODPM cumulative energy delta (µJ) / interval (ms). Rail identity may include multiple consumers. No conversion to CPU current is inferred.')
            for a,b in zip(points, points[1:]):
                if b[0] > a[0] and b[1] >= a[1]:
                    power['segments'].append([a[0],b[0],(b[1]-a[1])/(b[0]-a[0]),'Interval average power from native rail energy'])
    thread_time = defaultdict(float)
    thread_info = {}
    for row in tables['sched']:
        ts, dur, cpu = integer(row['ts']), integer(row['dur']), integer(row['cpu'])
        interval = clip_interval(ts, dur, start, end)
        if not interval:
            continue
        tid, utid = integer(row['tid']), row['utid']
        title = '%s [%s] / %s' % (null(row['thread']) or 'thread', tid, null(row['process']) or 'process unavailable')
        code = 'idle-task' if tid == 0 else 'task:' + utid
        detail = title + ('; exit unknown at trace end' if dur == -1 else '; end_state=' + str(null(row['end_state'])))
        tracks['cpu/%d/sched' % cpu]['segments'].append(interval + [code, detail])
        if tid != 0:
            thread_time[utid] += interval[1]-interval[0]
            thread_info[utid] = title
    chosen = set(sorted(thread_time, key=thread_time.get, reverse=True)[:top_threads])
    for row in tables['threads']:
        if row['utid'] not in chosen:
            continue
        interval = clip_interval(integer(row['ts']), integer(row['dur']), start, end)
        if not interval:
            continue
        title = thread_info[row['utid']]
        item = get('thread/' + title, title, 'Threads', note='Top threads by scheduled duration. Running includes interrupt execution; R = runnable, D = uninterruptible sleep. Thread IDs can differ between images.')
        detail = '%s; CPU=%s; io_wait=%s; blocked=%s; waker_utid=%s%s' % (
            row['state'], null(row['cpu']), null(row['io_wait']), null(row['blocked_function']),
            null(row['waker_utid']), '; exit unknown' if integer(row['dur']) == -1 else '')
        item['segments'].append(interval + [row['state'], detail])
    stacks = defaultdict(list)
    suspend_points = []
    for row in tables['events']:
        ts = integer(row['ts'])
        if not start <= ts <= end:
            continue
        t, cpu, name = (ts-start)/1e6, integer(row['cpu']), row['name']
        if cpu is None:
            continue
        if name == 'suspend_resume':
            suspend_points.append(t)
            item = get('system/suspend', 'Suspend / resume', 'System', 'event')
            item['points'].append([t, 1, 'action=%s start=%s' % (null(row['action']), null(row['start']))])
        elif name in ('sched_waking','sched_wakeup_new','sched_migrate_task'):
            item = get('cpu/%d/wake' % cpu, 'Wakeup / migration', 'CPU %d' % cpu, 'event')
            item['points'].append([t,1,'%s: %s pid=%s target=%s migration=%s→%s' %
                                   (name,null(row['comm']),null(row['pid']),null(row['target_cpu']),null(row['orig_cpu']),null(row['dest_cpu']))])
        elif name == 'softirq_raise':
            get('cpu/%d/raise' % cpu,'Softirq raised','CPU %d' % cpu,'event')['points'].append([t,1,'softirq_raise vec='+str(null(row['vec']))])
        elif name.endswith('_entry') or name.endswith('_start'):
            family = 'irq' if name == 'irq_handler_entry' else 'softirq' if name == 'softirq_entry' else 'timer' if name == 'hrtimer_expire_entry' else 'workqueue'
            identifier = row.get('irq') if family == 'irq' else row.get('vec') if family == 'softirq' else None
            detail = '%s %s %s' % (family, null(identifier) or '', null(row.get('detail')) or null(row.get('function')) or '')
            stacks[(cpu,family)].append((t,identifier,detail))
        elif name in ('irq_handler_exit','softirq_exit','hrtimer_expire_exit','workqueue_execute_end'):
            family = 'irq' if name == 'irq_handler_exit' else 'softirq' if name == 'softirq_exit' else 'timer' if name == 'hrtimer_expire_exit' else 'workqueue'
            stack = stacks[(cpu,family)]
            identifier = row.get('irq') if family == 'irq' else row.get('vec') if family == 'softirq' else None
            if stack and (identifier is None or stack[-1][1] == identifier):
                a, _, detail = stack.pop()
                if t > a:
                    item = get('cpu/%d/%s' % (cpu,'irq' if family in ('irq','softirq') else family),
                               'IRQ / softirq' if family in ('irq','softirq') else family, 'CPU %d' % cpu)
                    item['segments'].append([a,t,family,detail])
            else:
                run['warnings'].append('Unmatched %s exit on CPU %d; initial handler portion is unknown.' % (family,cpu))
    for (cpu,family), stack in stacks.items():
        if stack:
            run['warnings'].append('Open %s handler on CPU %d at trace end; unclosed duration omitted.' % (family,cpu))
    if suspend_points:
        run['warnings'].append('Suspend/resume events observed: idle intervals crossing these markers are unknown; inspect raw trace for untracked hotplug/discontinuities.')
        for item in tracks.values():
            if item['id'].endswith('/idle'):
                item['segments'] = [s for s in item['segments'] if not any(s[0] <= t <= s[1] for t in suspend_points)]
    for item in tracks.values():
        item['segments'].sort(key=lambda s:(s[0],s[1]))
        item['points'].sort(key=lambda p:p[0])
    run['tracks'] = list(tracks.values())
    run['warnings'] = list(dict.fromkeys(run['warnings']))
    run['cpus'] = sorted(cpus)
    run['deep_mapped'] = [int(cpu) for cpu,states in mapping.items() if any(s.get('deep') for s in states.values())]
    if vendor:
        add_vendor(run, tables, metadata, vendor)
    return run


def load_capture(path, label, processor=None, mapping_path=None, timeout=300, top_threads=8):
    root = Path(path)
    metadata, vendor = {}, []
    if root.is_dir():
        metadata = json.loads((root/'capture.json').read_text(encoding='utf-8'))
        if not metadata.get('capture_complete'):
            raise ValueError('Capture is incomplete; inspect recording.log and re-record')
        vendor = json.loads((root/'vendor.json').read_text(encoding='utf-8')) if (root/'vendor.json').exists() else []
        path = root/metadata.get('trace_file', 'trace.perfetto-trace')
    mapping = state_map(mapping_path)
    if not mapping and metadata.get('states'):
        mapping = {cpu[3:]:states for cpu,states in metadata['states'].items()}
    return build(extract(path, processor, timeout), label, mapping, metadata, vendor, top_threads)
