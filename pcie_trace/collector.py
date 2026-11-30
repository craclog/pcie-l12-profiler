"""ADB recording with optional read-only vendor sampling in device uptime."""
import json
import math
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .config import EVENTS, DETAIL_EVENTS, make_config

META_SCRIPT = r'''
printf '@cpus\n'; cat /sys/devices/system/cpu/present 2>/dev/null
printf '@available_events\n'
if [ -r /sys/kernel/tracing/available_events ]; then
  cat /sys/kernel/tracing/available_events
elif [ -r /sys/kernel/debug/tracing/available_events ]; then
  cat /sys/kernel/debug/tracing/available_events
fi
for c in /sys/devices/system/cpu/cpu[0-9]*; do
  for s in "$c"/cpuidle/state*; do
    [ -d "$s" ] || continue
    n=${c##*/}; k=${s##*/}
    printf '@%s/%s\n' "$n" "$k"
    cat "$s/name" 2>/dev/null
  done
done
'''


def command(serial, *parts):
    return ['adb'] + (['-s', serial] if serial else []) + list(parts)


def shell(serial, script, timeout=30):
    result = subprocess.run(command(serial, 'shell', script), capture_output=True,
                            text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError('ADB failed: ' + result.stderr.strip())
    return result.stdout


def parse_metadata(raw):
    from profiler import sections
    blocks = sections(raw)
    cpus = []
    for group in blocks.get('cpus', '').split(','):
        if not group:
            continue
        limits = group.split('-')
        if len(limits) == 1:
            cpus.append(int(group))
        elif len(limits) == 2:
            cpus.extend(range(int(limits[0]), int(limits[1]) + 1))
    states = {}
    for key, value in blocks.items():
        if key.startswith('cpu') and '/state' in key:
            cpu, state = key.split('/')
            states.setdefault(cpu, {})[state[5:]] = {'name': value, 'deep': False}
    available = blocks.get('available_events', '').splitlines()
    return {'cpus': sorted(set(cpus)), 'states': states, 'available_events': available}


def vendor_sample(serial, config):
    from profiler import sections, number
    lines = ['printf "@before\\n"; cat /proc/uptime']
    for metric in config['metrics']:
        lines.append('printf %s; cat %s 2>/dev/null; printf "\\n"' %
                     (shlex.quote('@' + metric['name'] + '\n'), shlex.quote(metric['path'])))
    lines.append('printf "@after\\n"; cat /proc/uptime')
    raw = sections(shell(serial, '\n'.join(lines)))
    before = number(raw.get('before', '').split()[0]) if raw.get('before') else None
    after = number(raw.get('after', '').split()[0]) if raw.get('after') else None
    if before is None or after is None or after < before:
        raise ValueError('Vendor sample missing valid device uptime')
    return {'before_ns': round(before * 1e9), 'after_ns': round(after * 1e9),
            'values': {m['name']: number(raw.get(m['name'])) for m in config['metrics']}}


def capture(args):
    from profiler import config_load
    if not math.isfinite(args.duration) or args.duration < .001:
        raise ValueError('duration must be at least 0.001 seconds')
    if not math.isfinite(args.vendor_interval) or args.vendor_interval < .1:
        raise ValueError('vendor interval must be at least 0.1 seconds')
    config = config_load(args.vendor_config)
    root = Path(args.output)
    if root.exists() and any(root.iterdir()):
        raise ValueError('Capture directory is not empty; choose a fresh output directory')
    metadata = parse_metadata(shell(args.serial, META_SCRIPT))
    text = make_config(args.duration, args.detail, args.pmu)
    root.mkdir(parents=True, exist_ok=True)
    (root/'config.pbtxt').write_text(text, encoding='utf-8')
    remote = '/data/misc/perfetto-traces/pcie-l12-' + uuid.uuid4().hex + '.perfetto-trace'
    requested = EVENTS + (DETAIL_EVENTS if args.detail else ())
    available = set(metadata['available_events'])
    metadata.update(label=args.label, duration_requested_s=args.duration,
                    requested_events=list(requested),
                    unavailable_events=[e for e in requested if e.replace('/', ':') not in available] if available else None,
                    vendor_config=config, vendor_interval_s=args.vendor_interval,
                    pmu=args.pmu, detail=args.detail, remote_trace=remote,
                    trace_file='trace.perfetto-trace', synthetic=False)
    samples, errors, stop = [], [], threading.Event()

    def poll():
        while not stop.is_set():
            started = time.monotonic()
            try:
                samples.append(vendor_sample(args.serial, config))
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                errors.append(str(exc))
            stop.wait(max(0, args.vendor_interval - (time.monotonic() - started)))

    worker = None
    try:
        # The original counter collector remains read-only. This separate command
        # explicitly starts a Perfetto session and writes a trace on the device.
        if config['metrics']:
            worker = threading.Thread(target=poll, daemon=True)
            worker.start()
        result = subprocess.run(command(args.serial, 'shell', 'perfetto', '--txt', '-c', '-', '-o', remote),
                                input=text, text=True, capture_output=True, timeout=args.duration + 90)
        (root/'recording.log').write_text(result.stdout + '\n' + result.stderr, encoding='utf-8')
        if result.returncode:
            raise RuntimeError('Perfetto failed; see ' + str(root/'recording.log'))
        result = subprocess.run(command(args.serial, 'pull', remote, str(root/'trace.perfetto-trace')),
                                text=True, capture_output=True, timeout=120)
        if result.returncode:
            raise RuntimeError('Trace pull failed: ' + result.stderr.strip())
        if not (root/'trace.perfetto-trace').stat().st_size:
            raise RuntimeError('Perfetto produced an empty trace; inspect recording.log')
        metadata['capture_complete'] = True
    finally:
        stop.set()
        if worker is not None:
            worker.join(timeout=35)
        metadata['vendor_errors'] = errors
        (root/'capture.json').write_text(json.dumps(metadata, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        (root/'vendor.json').write_text(json.dumps(samples, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    print(root/'trace.perfetto-trace')
    print('Capture saved. Remote trace retained at ' + remote)
