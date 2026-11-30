# Perfetto 기반 CPU 전류 영향 인자 타임라인

`trace-capture`는 Perfetto 녹화와 pull을 수행하고, `trace-report`는 원본 trace를 공식 Trace Processor로 분석해 **동일 시간축의 timing diagram**을 만듭니다. 수동 SQL/CSV 변환은 필요하지 않습니다. 기존 `collect`, `compare`, `idle-report`도 유지됩니다.

## 바로 실행

호스트에 Python 3.8+, Android platform-tools(`adb`), 현재 버전의 [공식 Perfetto Trace Processor](https://perfetto.dev/docs/reference/trace-processor-cli)를 준비하세요. Android 기기는 USB 디버깅과 Perfetto/ftrace 권한이 필요합니다. 자동 root, governor 변경, ASPM register 쓰기는 하지 않습니다.

Trace Processor는 `PATH`에서 `trace_processor` 또는 `trace_processor_shell`을 찾으며, 별도 위치는 `--trace-processor PATH`로 지정합니다. 현재 `query --format csv` 인터페이스가 필요합니다. 도구나 실행 파일을 자동으로 다운로드하지 않습니다.

```sh
adb devices
# L1.2 활성화 이미지: 동일 워크로드를 실행하고 온도·FPS 안정화
python3 profiler.py trace-capture --label L12-enabled \
  --duration 60 --output results/enabled

# 비활성화 이미지로 교체한 뒤 동일 조건으로 반복
python3 profiler.py trace-capture --label L12-disabled \
  --duration 60 --output results/disabled

python3 profiler.py trace-report \
  --enabled results/enabled --disabled results/disabled \
  --output results/power-report.html
```

`results/power-report.html`을 브라우저에서 여세요. 한 번만 측정한 경우 `--disabled`를 생략해 단일 trace 보고서를 만들 수 있습니다. 기존 `.perfetto-trace` 파일도 폴더 대신 직접 입력할 수 있습니다. 원본에 기록되지 않은 지표는 소급 생성하지 않습니다.

기기 없이 모양과 조작을 보려면:

```sh
python3 profiler.py trace-demo --output demo/power-report.html
```

데모는 4코어·2초 길이의 **합성 데이터**이며 측정 결과나 원인 분석의 증거가 아닙니다.

## 측정 인자와 해석

| 인자 | 기록 / 표시 | 해석 범위 |
| --- | --- | --- |
| 코어 idle 상태 | `power/cpu_idle` 상태 블록 | 커널 idle 요청. 하드웨어 진입 성공을 보장하지 않음 |
| 주파수 | `power/cpu_frequency`, 250ms cpufreq polling | 요청/보고 클럭. idle도 포함하며 active-only 실측 클럭이 아님 |
| 코어 실행 스레드·busy | `sched_switch`, 프로세스/스레드 이름 | 스케줄러 소유 시간. IRQ 실행 시간도 포함 |
| Runnable 대기·블록 | `sched_waking`, Trace Processor `thread_state` | Running / R / R+ / D / S 타임라인. 선택한 상위 스레드만 표시 |
| Wakeup·migration | `sched_waking`, `sched_wakeup_new`, `sched_migrate_task` | 이벤트 발생 CPU에 표시. target/destination CPU는 상세 정보에 표시 |
| IRQ·softirq | entry/exit 쌍의 handler 구간 | 중첩 handler는 구간 합집합으로 계산해 이중 합산 방지 |
| 온도·주파수 제한 | thermal 이벤트, CPU frequency limits | 이벤트/드라이버가 지원하는 경우. 온도 기본 trace 값은 m°C→°C |
| MIF/INT/DSU 등 클럭 | devfreq 250ms polling, clock_set_rate | 기기에 노출된 노드/이벤트만 가능. 정확한 도메인 이름은 벤더 정의 |
| 배터리 전류·전압 | `android.power`, 1초 polling | **기기 전체 값**. CPU 전류로 바꾸어 부르지 않음 |
| ODPM rail energy / 평균 전력 | `android.power`, IPowerStats HAL | 지원 rail의 누적 µJ와 ΔµJ/Δms=mW. rail에 여러 소비자가 있을 수 있음 |
| PCIe L1.2·클러스터·CPU rail | 선택적 벤더 scalar polling | 검증된 읽기 전용 노드가 필요. counter는 구간 평균 rate |
| 외부 CPU rail 전류 | 시간 정렬된 계측 CSV | trace와 이미 동기화된 timestamp가 필요 |
| PMU cycles/instructions | 선택적 `--pmu` | raw sampled counter가 제공될 때 표시. IPC/실행당 에너지 자동 추론 없음 |

지원하지 않거나 관측하지 못한 항목은 N/A입니다. 전체 커버리지 표에서 지표군별 실제 데이터가 있는지 확인하세요. 이벤트 부재를 CPU offline이나 실제 활동 0의 증거로 사용하지 않습니다.

## 보고서 조작과 출력

- 공통 Start/End(ms)로 모든 트랙을 함께 확대·축소합니다. 드래그로 특정 구간을 확대할 수도 있습니다.
- 커서를 움직이면 같은 시각의 idle, 클럭, 실행 스레드와 전류를 함께 읽습니다.
- Tracks 필터로 특정 코어, 전류, 상위 스레드, 온도, 벤더 지표만 볼 수 있습니다.
- Enable/Disable은 **별도 실험을 각 trace 시작=0으로 맞춘 것**입니다. 두 이미지 사이에 이벤트 수준 동기화를 주장하지 않습니다.
- `Selected window`는 해당 시간 창의 통계를 다시 계산합니다. `Export window CSV`는 현재 보이는 트랙의 선택 구간 통계를 저장합니다.

파일 출력:

| 파일 | 내용 |
| --- | --- |
| `power-report.html` | 외부 라이브러리 없는 단일 HTML, 공통 축·커서·필터 |
| `power-report.csv` | 전체 구간 통계 |
| `power-report.bins.csv` | 기본 100ms 구간별 통계. `--bin-ms 10` 등으로 변경 가능 |

Busy는 **관측된 scheduler 구간** 대비 비-idle task 비율이며, 관측 범위는 coverage에 따로 표시합니다. Deep은 선택 구간 전체 대비 검증된 상태 체류율입니다. Thread 통계는 runnable wait ms입니다. IRQ/workqueue/timer는 기록된 구간 길이이며 coverage를 측정 완전성처럼 표시하지 않습니다. 주파수/전류 평균은 유효 구간 길이로 가중합니다. CPU/IRQ/스레드의 겹치는 시간을 서로 더하지 마세요.

숫자 gauge의 마지막 샘플 이후는 채우지 않습니다. native sampled counter의 중간 간격도 최대 2초까지만 hold합니다. CPU idle/주파수의 이벤트 상태는 다음 전환 또는 trace 경계까지 유지해 표시하되, 마지막 상태의 실제 exit 시각은 알 수 없습니다. 큰 구간의 rail 전력은 endpoint energy 차이의 **구간 평균**이며 순간 전력 파형이 아닙니다.

## Deep idle 매핑

`trace-capture`는 코어별 sysfs idle 상태 이름을 저장하지만 **deep=true를 자동 부여하지 않습니다**. 검증한 상태를 [상태 매핑 예제](../perfetto/idle-states.example.json) 형식으로 별도 작성하세요.

```sh
python3 profiler.py trace-report --enabled results/enabled --disabled results/disabled \
  --state-map-enabled results/enabled-states.json \
  --state-map-disabled results/disabled-states.json \
  --output results/power-report.html
```

state0/state1 번호만으로 deep idle을 판단하지 않습니다. 매핑이 없는 코어의 deep 합계는 N/A입니다. 클러스터/DSU/전원 도메인의 실제 power collapse는 벤더 하드웨어 카운터로 확인해야 합니다.

## PCIe L1.2 / CPU rail / 클러스터 지표 연결

기존 `config.example.json`을 복사하고, 실제 기기의 검증된 숫자 노드만 남기세요. 예제 `REPLACE_WITH_...` 경로는 실제 경로가 아닙니다. 예를 들어 CPU rail current와 PCIe 누적 체류 카운터, 클러스터 deep idle, MIF/INT/DSU 클럭을 함께 읽을 수 있습니다.

```sh
cp config.example.json config.local.json
# 검증된 경로·단위로 수정하고 불필요한 항목 삭제
python3 profiler.py trace-capture --label L12-enabled --output results/enabled \
  --vendor-config config.local.json --vendor-interval 1
```

같은 설정으로 비활성화 이미지에서도 반복합니다. `gauge`는 샘플×scale, `counter`는 Δcounter/Δ초×scale입니다. 누적 µs를 체류율(%)로 바꾸려면 scale=0.0001입니다. reset/감소·누락은 구간을 제외합니다.

벤더 샘플은 각 읽기 전후의 `/proc/uptime`을 저장하고 trace의 **BOOTTIME clock snapshot**으로 정렬합니다. snapshot이 없으면 해당 트랙은 생략하며 경고합니다. 호스트 수신 시간을 대신 끼워 맞추지 않습니다. `/proc/uptime`의 약 10ms 양자화와 읽기 순서·ADB 지연이 있으므로 이 트랙은 이벤트 수준의 정밀 timing이 아닙니다. gauge는 다음 샘플까지 최대 2 polling interval만 hold하며, counter는 해당 구간의 평균 rate입니다. polling은 추가 CPU 부하를 만듭니다.

## 외부 CPU rail 전류 연결

계측기의 시간축을 trace에 맞춘 CSV를 준비합니다. 장비의 trigger/동기화 수단으로 offset·drift를 확인한 후, **해당 trace 시작 기준** `trace_time_ms`로 변환하세요. 도구가 알 수 없는 시간 offset을 추측하지 않습니다.

```csv
trace_time_ms,current_ma
0,80.1
10,82.4
20,81.8
```

```sh
python3 profiler.py trace-report --enabled results/enabled --disabled results/disabled \
  --current-enabled results/enabled-current.csv \
  --current-disabled results/disabled-current.csv \
  --current-max-gap-ms 100 \
  --output results/power-report.html
```

`--current-max-gap-ms`보다 긴 간격은 초과 부분을 Unknown으로 표시합니다. 마지막 전류 샘플 이후도 Unknown입니다. 기본값은 1000ms입니다. CSV에는 CPU rail 실측 전류를 넣으세요. 배터리 전체 전류를 넣고 CPU 전류라고 해석하면 안 됩니다.

## 상세 기록 / PMU

`trace-capture --detail`은 workqueue 실행과 high-resolution timer callback 이벤트를 추가합니다. `--pmu`는 `linux.perf`에 99Hz CPU clock timebase와 hardware cycles/instructions followers를 요청합니다. 기기 Perfetto 버전, PMU 접근 권한과 지원 여부에 따라 N/A일 수 있습니다. 기본 녹화에는 PMU가 없습니다. PMU는 idle·클럭을 바꾸거나 multiplex될 수 있으므로 별도 pass로 반복하고 기존 `pmu` 결과와 함께 검토하세요. raw sampled 값을 근거 없이 IPC로 환산하지 않습니다.

최대 기본 상위 8개 스레드를 각 이미지의 scheduled time으로 고릅니다. `--top-threads 16`처럼 변경할 수 있습니다(1~64). TID/UTID는 이미지/실행마다 달라질 수 있어 이름과 TID를 함께 표시하며, 서로 다른 TID의 동일 스레드 여부를 자동 단정하지 않습니다.

## 실패·검증·측정 조건

- 출력 capture 폴더는 새 경로 또는 빈 폴더여야 합니다. 실패 시에도 config, recording.log, capture.json을 남깁니다. 실패한 녹화를 정상 결과로 분석하지 않습니다.
- trace는 기기에 UUID 경로로 기록하며, pull 후에도 원본을 보존합니다. `capture.json`의 `remote_trace`를 확인하세요. 자동으로 기기 파일을 삭제하지 않습니다.
- Trace Processor가 `data_loss`를 보고하면 보고서 생성을 중단합니다. 이벤트 부하를 줄이거나 `pcie_trace/config.py`의 버퍼 설정을 조정한 뒤 재측정하세요. loss=0도 모든 하드웨어 전환 관측의 보장은 아닙니다.
- 읽을 수 있으면 available_events와 요청 이벤트 목록을 저장합니다. 권한 때문에 목록을 읽지 못한 경우 지원 여부는 unknown입니다.
- suspend_resume 이벤트를 가로지르는 idle 구간은 제외합니다. untracked CPU hotplug는 자동으로 복원할 수 없습니다. 카메라 ON 같은 안정 구간을 사용하고 원본 trace도 보존하세요.
- USB, tracing, vendor polling, PMU 자체가 측정 대상에 영향을 줍니다. 동일 조건에서 외부 전류 baseline을 먼저 얻고, 이미지 순서를 번갈아 반복하세요. 시간적으로 함께 움직인다는 이유만으로 인과관계를 확정하지 않습니다.
- 수집물에는 프로세스/스레드 이름, IRQ 이름, 벤더 경로와 전류가 포함될 수 있습니다. 공개 저장소에는 소스·플레이스홀더·합성 fixture만 올리세요.

검증 명령:

```sh
python3 -m unittest -v
PCIE_TRACE_PROCESSOR=/path/to/trace_processor python3 -m unittest -v test_power_trace.TraceProcessorIntegrationTests
```

기기 없이 동작하는 단위 테스트와 synthetic native Perfetto protobuf 통합 테스트를 제공합니다. 실제 기기의 권한·이벤트 지원·하드웨어 전원 상태는 해당 기기에서 검증해야 합니다.

참고: [Perfetto CPU scheduling](https://perfetto.dev/docs/data-sources/cpu-scheduling), [CPU frequency/idle](https://perfetto.dev/docs/data-sources/cpu-freq), [Power sources](https://perfetto.dev/docs/data-sources/battery-counters), [Perfetto PMU](https://perfetto.dev/docs/getting-started/cpu-profiling), [Trace Processor CLI](https://perfetto.dev/docs/reference/trace-processor-cli).
