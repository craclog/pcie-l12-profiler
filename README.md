# PCIe L1.2 CPU Activity Compare · v0.2

Android camera-preview A/B diagnostic tool. Collect two independent 60-second measurements, then compare them offline in one HTML dashboard. No CPU rail current or voltage acquisition. No third-party Python packages. Python 3.9+, ADB, and (for event-driven analysis) a locally installed Perfetto `trace_processor_shell` or compatible `trace_processor` wrapper. Root/userdebug is often required for system-wide PMU counters. The tool does not toggle ASPM, DVFS, or camera settings.

## Repository setup / 저장소 사용 안내

이 저장소는 첨부된 **pcie-power-compare v0.2**를 기준으로 전환했습니다. 실행 파일은 `pcie_power.py`이며 `collect`로 각각 수집한 JSON을 `report`로 비교합니다. 이전 `profiler.py` / `trace-capture` / `trace-report` 흐름을 대체하며, 이전 형식의 수집 JSON과 설정 파일은 이 버전의 입력 형식으로 자동 변환하지 않습니다. Python 최소 버전은 3.9입니다.

```sh
git clone https://github.com/craclog/pcie-l12-profiler.git
cd pcie-l12-profiler
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
pcie-power-compare --help
```

`pcie-power-compare`와 기존 설치 명령 이름 `pcie-l12-profiler`는 모두 새 `pcie_power.py` CLI를 실행합니다. 패키지 버전은 저장소의 배포 순서를 유지하며, 대시보드 기반 구현은 첨부 v0.2입니다.

모든 Metric 표에는 **의미 / 해석** 열을 붙여 정의·단위·주의점을 한국어로 표시합니다. 벤더 지표에는 선택적으로 `"description": "노드의 의미"`를 설정할 수 있습니다. 전류·전압 입력과 표시를 제외한 구성은 유지합니다.

## Quick start

1. Install Android platform-tools and a locally approved [Perfetto Trace Processor](https://perfetto.dev/docs/reference/trace-processor-cli). Put `trace_processor_shell` (or compatible `trace_processor` executable) on PATH. Check `adb devices`, `adb shell simpleperf list`, and `adb shell simpleperf stat --help`. On an authorized userdebug device, run `adb root` manually if needed. `--su` enables `su 0` for sysfs/PMU; Perfetto still requires the shell to have trace permissions.
2. Boot the L1.2 **enabled** image, open preview with identical FPS/resolution/scene and wait 15–30 seconds. Use the same configuration file for both runs. For a first pass without verified platform mappings, use `config.example.json` (unclassified idle states and policy groups will be shown).

```sh
python3 pcie_power.py collect --label L1.2-enable --duration 60 --interval 1 \
  --pmu --trace-processor trace_processor_shell \
  --config config.example.json --out results/enable.json
```

3. Boot the L1.2 **disabled** image whenever ready, reproduce the same camera scenario, and run:

```sh
python3 pcie_power.py collect --label L1.2-disable --duration 60 --interval 1 \
  --pmu --trace-processor trace_processor_shell \
  --config config.example.json --out results/disable.json
```

4. No device connection is needed to generate the report. Input files can come from different days; each run uses its own elapsed time zero. No clock synchronization between images is assumed.

```sh
python3 pcie_power.py report --enable results/enable.json --disable results/disable.json \
  --out results/comparison.html
open results/comparison.html  # macOS; on Linux use xdg-open or a browser
```

`report A.json B.json` is also accepted (A is Enable). The collector preserves a JSON file and, with trace capture enabled, a private sibling `.perfetto-trace` file. The report needs only the JSON pair. Files are not overwritten by collection unless `--overwrite` is passed. Use `--serial SERIAL` for multiple devices. Default duration/interval are 60 s/1 s. Without `--trace-processor`, the collector uses cumulative sysfs deltas; it cannot measure exact simultaneous all-core idle or active-weighted frequency. Without `--pmu`, hardware counters are N/A. PMU output versions vary; the collector requests verbose raw cumulative counters and uses actual elapsed durations.

## Dashboard

| Section | Data / display |
|---|---|
| Overview | Disable − Enable, total measured CPU cycles/s, active, deep idle, mean group simultaneous idle, PCIe L1.2 residency |
| 01 Per-core timeline | Each 1-second column is stacked state time fractions (not a sampled instantaneous state); reported DVFS clock and active % lines |
| 02 Core residency | Active / shallow / deep / unclassified / unknown 60-second stacked bars and table |
| 03 Active frequency distribution | Exact intersection of reported active and frequency intervals; time-weighted active clock, frequency-specific active residency; policy time-in-state separately |
| 04 Cluster & shared subsystem | Simultaneous all-cores-idle (software inference), unknown fraction, configured real HW cluster/DSU residency, MIF/INT/DSU frequency |
| 05 PMU | Per-core and cluster cycles/s, instructions/s, IPC, 1-second interval plots and coverage |
| 06 PCIe | Configured L1.2 actual residency, entries/exits, link configuration before/after |
| 07 Diagnostics | IRQ counts, context switches, software busy, idle entries, raw PMU, config, actual windows |

Blue = Enable, orange = Disable on A/B lines. Orange = Active, slate = Shallow, green = Deep, purple = Unclassified, gray = Unknown on state stacks. Percent deltas are percentage points. No measured current is included; the result is evidence about CPU activity/idle, not a quantitative electrical power result. The HTML has no external assets and requires no network.

## Configure the SoC (required for shallow/deep and real hardware cluster/PCIe residency)

Inspect actual device topology/state metadata before setting a mapping:

```sh
adb shell 'for c in /sys/devices/system/cpu/cpu[0-9]*; do for s in "$c"/cpuidle/state*; do [ -d "$s" ] || continue; echo "$s"; cat "$s/name" "$s/desc" 2>/dev/null; done; done'
adb shell 'for p in /sys/devices/system/cpu/cpufreq/policy*; do echo "$p"; cat "$p/related_cpus"; done'
adb shell 'ls /sys/bus/pci/devices'
```

Copy `vendor-metrics.example.json` to `device.local.json`, replace placeholder PCI BDFs and paths, and delete unsupported metrics. Supply verified `clusters` and `idle_state_map`. Example only (NOT universal):

```json
{
  "clusters": {"cluster0": [0,1,2,3], "cluster1": [4,5,6], "cluster2": [7]},
  "idle_state_map": {"default": {"0": "shallow", "1": "deep"}, "cpu7": {"1": "shallow", "2": "deep"}},
  "pci_devices": [],
  "metrics": []
}
```

Per-core mapping takes precedence over default for listed IDs; unmapped IDs are unclassified. **Do not assume state0 is shallow or state1 deep.** Explicit groups must be actual physical clusters confirmed for your chip. Without them, frequency-policy groups are shown with `(policy)` labels, not treated as physical clusters. Actual cluster power gating requires a dedicated HW residency counter. The intersection of idle states is not proof of power gating. Policy clock events may be emitted only on one CPU: unreported core frequencies remain unknown rather than assuming a sibling's clock.

Vendor metrics format: `name`, `path`, `kind`, `unit`, `scale`. `gauge` = instantaneous value converted with scale; `counter` = delta × scale / elapsed seconds; `residency` = delta × scale / elapsed seconds × 100 (scale to seconds, unit `%`). Use names `pcie_l12_residency`, `pcie_l12_entries`, `pcie_l12_exits`, `cluster0_deep_idle`, `dsu_idle`, `mif_freq`, `int_freq`, `dsu_freq` so metrics appear in corresponding sections. Read only safe non-destructive scalar files. Do not use clear-on-read registers or nodes that wake the endpoint. Confirm units, resets and counter scope with SoC owner. Counter resets are not reconstructed; missing values are N/A. Current/voltage config entries are rejected.

## Measurement and validity

- Perfetto captures `power/cpu_idle` and `power/cpu_frequency` concurrently with the sysfs/PMU collector, then analyzes `counter`/`cpu_counter_track` using trace processor. It uses trace bounds and splits transition intervals at exact elapsed second boundaries. There is no extrapolation before the first event. Report includes actual trace duration; trace data loss/error stats cause rejection and fallback. Unknown intervals are visible. The timestamp of the first captured event need not be exactly the start of the sysfs/PMU windows. Their elapsed timelines are comparable descriptively, not tightly synchronized.
- Active is the non-idle state (idle exit value `-1` or `0xffffffff`); it is not identical to scheduler execution. Sysfs fallback uses `elapsed - sum(idle deltas)` as an estimate and marks invalid/missing intervals unknown. It does not make up exact state transitions. The Linux cpuidle data are software accounting, not guaranteed HW state. Frequency event data are reported DVFS frequency, not hardware clock readback.
- PMU requests `simpleperf stat -a --per-core --group cpu-cycles,instructions --interval 1000 --verbose --duration 60`. The verbose counters provide raw counts and enabled/running times; cumulative blocks are differenced using actual elapsed time. Rates use raw (unscaled) counts, so low coverage can undercount; group sums require all member cores. IPC uses the ratio of paired counters, not average core IPC. Some Simpleperf builds stop before printing a final interval; the actual PMU span is recorded. Older parsable non-verbose data can provide run totals but no interval lines. `--pmu-extra` collects optional extra supported events, stored in raw output.
- Keep sensor mode, FPS/resolution, preview scene, display brightness/refresh rate, temperature, charging state, CPU governor, radio conditions and background workload comparable. Repeat A/B at least five times (one report per pair). The tool does not establish statistical significance or causality. USB polling and PMU/trace may alter idle behavior. Run a separate low-overhead baseline if needed. If a device exposes no PCIe link sysfs, state bits and actual L1.2 residency cannot be confirmed automatically.
- Report uses actual durations; missing trace/PMU/vendor counters show warnings or N/A. A/B time axis alignment is relative, not event correspondence across measurements. Mixed configurations or source types are warned; interpret matching semantics only.

## Demo and tests

```sh
python3 pcie_power.py demo --out-dir demo-output
python3 -m unittest discover -s tests -v
```

Synthetic 8-core/3-cluster demo is labeled in the report. It is not real device data. Unit tests cover trace interval splitting, active/frequency overlap, simultaneous idle, missing/reset counters, PMU deltas, cluster sums, independent input start times, offline HTML and escaping. The upstream archive tests did not require a device. This repository additionally checks the real official Trace Processor against synthetic native Perfetto data. Hardware capture and SoC-specific behavior still need verification on the target device. The native shell smoke test uses Linux /proc and is skipped on macOS; CI runs it on Linux.

References: [Perfetto CPU frequency/idle](https://perfetto.dev/docs/data-sources/cpu-freq), [Trace Processor CLI](https://perfetto.dev/docs/reference/trace-processor-cli), [trace data loss](https://perfetto.dev/docs/concepts/buffers), [Linux CPUIdle](https://docs.kernel.org/admin-guide/pm/cpuidle.html), [CPUFreq stats](https://docs.kernel.org/cpu-freq/cpufreq-stats.html), [Simpleperf reference](https://android.googlesource.com/platform/system/extras/+/refs/heads/main/simpleperf/doc/executable_commands_reference.md).

## Publish source only

Review staged files. Keep all real capture JSON, traces, device identifiers, proprietary paths and local configuration out of public repos. Output under `results/` and `demo-output/` is ignored. No open-source license is assigned yet.
