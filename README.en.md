# PCIe L1.2 Profiler

[한국어](README.md) | English

A read-only ADB-based Android CPU workload comparison tool for PCIe L1.2 on/off experiments. Python 3.8+ standard library only. Generates a self-contained HTML report (SVG graphs, no CDN) and CSV summary. No firmware changes, ASPM writes, or vendor-specific addresses are built in.

## Integrated Perfetto power-factor timelines

`trace-capture` records a native Perfetto trace and pulls it from the device. `trace-report` invokes the official current Trace Processor and renders aligned multi-track timing diagrams: per-core idle, frequency, scheduled thread, IRQ/softirq, wakeups/migrations, top-thread Running/R/D states, thermal/frequency limits, devfreq, battery and ODPM rail counters where available. Optional vendor nodes add PCIe/cluster residency and CPU rail current; aligned instrument CSVs add external CPU rail current.

```sh
python3 profiler.py trace-capture --label L12-enabled --duration 60 --output results/enabled
# Repeat after switching images and reproducing the same stabilized workload:
python3 profiler.py trace-capture --label L12-disabled --duration 60 --output results/disabled
python3 profiler.py trace-report --enabled results/enabled --disabled results/disabled \
  --output results/power-report.html
python3 profiler.py trace-demo --output demo/power-report.html
```

Prepare `adb` and the [official Trace Processor](https://perfetto.dev/docs/reference/trace-processor-cli) separately. The report requires the current `query --format csv` CLI; set `--trace-processor PATH` if it is not on PATH. No automatic executable downloads. A single trace or existing native trace files are also supported; `--disabled` is optional.

The offline HTML uses shared time-window controls, drag zoom, a synchronized cursor, track/image filters and selected-window CSV export. It also saves whole-run CSV and configurable time-bin CSV (`--bin-ms`, default 100ms). Missing channels remain N/A. Known trace data loss aborts analysis. Mapped deep idle is never inferred from a state number, and battery current is never relabeled as CPU current. IRQ durations use interval unions rather than summing nested handlers.

Optional `trace-capture --vendor-config config.local.json` samples verified read-only scalar nodes, aligned using device uptime and BOOTTIME clock snapshots. If clock alignment is unavailable, these tracks are omitted with a warning. External current CSVs require `trace_time_ms,current_ma` already synchronized to that recording; use `trace-report --current-enabled FILE --current-disabled FILE`. No unknown instrument offset is guessed. Polling and tracing can perturb the measured workload.

`--detail` adds workqueue/timer callback tracing. `--pmu` requests sampled cycles/instructions and can affect idle; supported raw counter tracks are shown without inferred IPC. Capture writes an explicit device trace session/file while preserving CPU/PCIe power settings. Full procedures, timestamp/coverage semantics and limitations: [power-factor guide (Korean)](docs/power-timeline.md).

## Install

Clone this repository and run `python3 profiler.py` directly, or install an isolated command-line tool:

```sh
git clone https://github.com/craclog/pcie-l12-profiler.git
cd pcie-l12-profiler
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
pcie-l12-profiler --help
```

Android platform-tools (`adb`) must be installed separately for device collection. `pcie-l12-profiler` accepts the same arguments as `python3 profiler.py`.

## Quick start

Install Android platform-tools and Python on the host. Use a test device with USB debugging enabled. On an authorized userdebug/eng build, `adb root` may be needed for some counters. This tool does not request root itself.

```sh
adb devices
# Boot L1.2-enabled image; start identical camera preview; stabilize temperature/FPS.
python3 profiler.py collect --label L12-enabled --output results/enabled.json
# Boot L1.2-disabled image; reproduce the same camera workload.
python3 profiler.py collect --label L12-disabled --output results/disabled.json
python3 profiler.py compare --enabled results/enabled.json --disabled results/disabled.json --output results/report.html
```

Open `results/report.html` in any modern browser. Each collection targets 60 s (actual device uptime interval is recorded), with samples approximately every 1 s, including both endpoints. Use `--serial SERIAL` if multiple devices are attached, `--interval 5` for lower polling frequency, or `--duration 60 --interval 60` for a two-snapshot baseline. The latter is useful for cumulative counters, not instantaneous gauges. Keep output files separate between runs. `--current-ma` accepts an independently measured mean CPU rail current for the corresponding window; do not enter whole-device battery current as CPU current.

```sh
python3 profiler.py demo --output demo
python3 -m unittest -v
```

Demo values are synthetic, explicitly marked. No device is needed for the demo or unit tests.

## Per-core idle timing diagram

The optional `idle-report` command renders **event-driven CPU idle transitions**, with paired Enable/Disable lanes per core, time-window controls, zoom, interval details, and full-recording totals in HTML/CSV. It imports Perfetto counter CSV exports; the one-second cumulative snapshots from `collect` cannot reconstruct transition times.

```sh
python3 profiler.py idle-demo --output demo/idle-report.html
python3 profiler.py idle-report --enabled results/enabled-idle.csv \
  --disabled results/disabled-idle.csv --cpus 0,1,2,3 \
  --output results/idle-report.html
```

The demo is synthetic. Record each image separately using [perfetto/idle.pbtxt](perfetto/idle.pbtxt), then export events using [perfetto/idle-events.sql](perfetto/idle-events.sql) with the official Trace Processor CLI:

```sh
adb shell perfetto --txt -c - \
  -o /data/misc/perfetto-traces/l12-enabled.perfetto-trace < perfetto/idle.pbtxt
adb pull /data/misc/perfetto-traces/l12-enabled.perfetto-trace results/
trace_processor query --format csv -f perfetto/idle-events.sql \
  results/l12-enabled.perfetto-trace > results/enabled-idle.csv
```

Repeat for the disabled image with separate paths. Perfetto recording writes a trace file on the device and can perturb idle. Its host Trace Processor is an optional external tool, separate from this package's standard-library runtime.

State 0 is an idle state; 4294967295/-1 is an exit to not-idle. States are **not automatically classified as deep**. Copy [the state-map example](perfetto/idle-states.example.json), verify names and deep states independently for each core/image, and pass `--state-map-enabled` / `--state-map-disabled`. Without a verified deep mapping, deep totals remain N/A.

The initial state and cores without events remain unknown. Report generation rejects known trace data loss. The last state extends to the trace boundary, with no inferred exit time beyond it. Use a workload without untracked CPU hotplug or suspend discontinuities; loss counters alone do not prove completeness. These are kernel idle transitions, not proof of physical core/cluster power state. See the [detailed recording guide (Korean)](docs/idle-timeline.md) and [Perfetto idle event documentation](https://perfetto.dev/docs/data-sources/cpu-freq).

## What is measured?

| Metric | Source / interpretation |
|---|---|
| CPU busy per core, aggregate, equivalent cores | `/proc/stat` deltas; excludes idle and iowait; not a hardware active-state counter |
| CPU busy by frequency policy | Mean of observed related CPU busy ratios; policy may not equal physical cluster |
| Core idle residency and entry rate | `cpuidle/state*/time` (us), `usage`; SW-accounted states, not guaranteed hardware residency |
| Clock residency distribution and mean | `cpufreq/policy*/stats/time_in_state` deltas; includes idle, not active-weighted |
| Clock samples | `scaling_cur_freq`, requested/reported kHz; not an actual-clock guarantee |
| Context switches / IRQ / softirq rates | `/proc/stat`; named IRQ deltas via `/proc/interrupts` when readable |
| PCIe L1.2, HW cluster idle, MIF/INT/DSU, rail current | Optional configured vendor scalar nodes |
| PMU cycles / instructions / IPC / stall events | Separate 60 s Simpleperf run; coverage displayed when verbose CSV is recognized |

All counter deltas use device uptime. Negative deltas and missing fields are omitted. Percentages over 100 can occur from read skew or wrong vendor units; investigate rather than clamp. Coverage indicates the fraction of interval duration with available samples, not confidence or hardware counter residency. CPU offline/hotplug, different IRQ identifiers, and policy mappings must be checked. Sampling is not atomic. No IRQ duration, thread scheduling trace, or active-only clock is inferred. Use Perfetto for those. `time_in_state` may not be enabled in vendor kernels.

### Vendor metrics

Copy `config.example.json` to `config.local.json`, replace placeholders with verified, read-only, numeric scalar nodes; delete entries you cannot obtain. Run both `collect` commands with `--config config.local.json`. Same configuration is required for comparison. `gauge` = sampled value times scale; `counter` = delta / elapsed seconds times scale. Example: cumulative L1.2 residence in microseconds yields percent with scale `0.0001`; if counter uses ticks or nanoseconds, adjust. Multi-line/vendor register dumps are not supported directly. Absent metrics show N/A. Actual L1.2 entry/exit/residency and hardware cluster state depend on the PCIe controller and SoC. Verify ASPM L1.2 enablement on root port and endpoint separately (e.g. `lspci -vv` where supported); configuration is not proof of residency. Do not poll PCIe config space or intrusive registers during a baseline measurement. Gauge averages are approximate (end-of-interval sample weighted by elapsed time).

### PMU (separate pass)

```sh
adb shell simpleperf list
# Repeat on each image with the same stabilized camera workload:
python3 profiler.py pmu --output results/enabled-pmu.txt
# After changing image:
python3 profiler.py pmu --output results/disabled-pmu.txt
python3 profiler.py compare --enabled results/enabled.json --disabled results/disabled.json \
  --pmu-enabled results/enabled-pmu.txt --pmu-disabled results/disabled-pmu.txt \
  --output results/report.html
```

Default group is `cpu-cycles,instructions`; optionally use `--events cpu-cycles:k,instructions:k` for a separate kernel-only comparison, or `--events cpu-cycles,instructions,stalled-cycles-backend` if supported. Do not assume raw events are comparable across different core types. Some simpleperf versions do not expose the expected CSV format; raw output is embedded even if parsing fails. PMU coverage is running/enabled time; scaled counts are estimates when multiplexed. Compare equal duration runs, inspect warnings, and prefer ≥99% coverage for IPC. PMU may keep clocks active or affect deep idle. Do not use `--use-devfreq-counters`, which changes governors. Source: [AOSP Simpleperf command reference](https://android.googlesource.com/platform/system/extras/+/main/simpleperf/doc/executable_commands_reference.md), [CSV implementation](https://android.googlesource.com/platform/system/extras/+/main/simpleperf/cmd_stat.cpp).

## Measurement protocol

1. Verify same board, camera mode, sensor/FPS/resolution, brightness, temperature, radio conditions, governor, and rail identity. Verify actual L1.2 state.
2. Measure externally without profiling first; record voltage as well as current when possible. Run the 60 s software counter pass separately, then PMU pass. Avoid logging in the measured window. ADB/sysfs reads themselves create CPU work.
3. Repeat at least five times, alternate image order where practical, and repeat with camera OFF. Keep same measurement interval and config. Compare run-to-run variance externally; this version compares two runs at a time, not a statistical test.
4. If CPU busy/cycles/instructions are similar but deep idle changes, inspect hardware cluster/power domain residency. If cycles increase without instructions, inspect stalls and MMIO latency. If all CPU metrics match, verify rail consumers, voltage and actual hardware power states. Correlation is not proof.

Public repository safety: commit only generic source, placeholder config and synthetic tests. Never commit captures (build fingerprints, IRQ names, proprietary paths), real rail results, or device identifiers. Review `git status` before pushing.

## Linux references
- [CPUIdle](https://docs.kernel.org/admin-guide/pm/cpuidle.html)
- [CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html)
- [proc filesystem](https://docs.kernel.org/filesystems/proc.html)
