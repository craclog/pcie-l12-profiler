# PCIe L1.2 Profiler

[![Tests](https://github.com/craclog/pcie-l12-profiler/actions/workflows/tests.yml/badge.svg)](https://github.com/craclog/pcie-l12-profiler/actions/workflows/tests.yml)

한국어 | [English](README.en.md)

PCIe L1.2 **활성화/비활성화 펌웨어 이미지 사이의 CPU 소모전류 차이**를 조사하기 위한 Android 프로파일러입니다. 동일한 워크로드에서 ADB와 Perfetto로 CPU 사용률, idle, 주파수, 스케줄링, 인터럽트 등 소모전류에 영향을 줄 수 있는 동작을 비교합니다.

Python 3.8 이상에서 표준 라이브러리만으로 실행하며, 네트워크 없이 열 수 있는 HTML 보고서와 CSV 요약을 생성합니다. 기기의 펌웨어나 ASPM 설정을 변경하는 기능은 없습니다. 이미지 교체와 워크로드 실행은 사용자가 진행합니다.

> 이 프로젝트는 CPU 동작 인자를 분석합니다. 전류나 rail 정보는 수집·입력·표시하지 않습니다. 타임라인의 상관관계만으로 원인을 확정하지는 않습니다.

## Perfetto 통합: 전류 영향 인자 timing diagram

**수집 → 원본 trace 분석 → 시간대별 비교**를 연결했습니다. 코어별 idle/주파수/실행 스레드, IRQ/softirq, wakeup/migration, 상위 스레드의 runnable 대기·블록 상태, 온도·주파수 제한, devfreq를 공통 시간축과 커서로 확인합니다. 지원하지 않는 지표는 N/A로 남습니다.

호스트에 Python, `adb`, 현재 버전의 [공식 Perfetto Trace Processor](https://perfetto.dev/docs/reference/trace-processor-cli)를 준비하세요.

```sh
# 각 이미지에서 동일 워크로드를 안정화한 뒤 각각 실행
python3 profiler.py trace-capture --label L12-enabled --duration 60 --output results/enabled
python3 profiler.py trace-capture --label L12-disabled --duration 60 --output results/disabled

python3 profiler.py trace-report --enabled results/enabled --disabled results/disabled \
  --output results/power-report.html

# 기기 없이 UI 확인 (합성 데이터)
python3 profiler.py trace-demo --output demo/power-report.html
```

HTML은 시간 구간 입력·드래그 확대, 공통 커서, 코어/인자/이미지 필터와 선택 구간 CSV 내보내기를 지원합니다. 전체 통계 CSV와 기본 100ms 구간별 `.bins.csv`도 생성합니다. PCIe/클러스터 벤더 노드 연결, deep idle 매핑, PMU 및 자세한 사용법은 **[Perfetto 전류 영향 인자 가이드](docs/power-timeline.md)**를 참고하세요.

## 카운터 수집 빠른 실행

호스트에 Python과 Android platform-tools(`adb`)를 설치하고, USB 디버깅을 허용한 테스트 기기를 연결합니다. 일부 카운터는 허가된 userdebug/eng 기기에서 `adb root`가 필요할 수 있습니다. 도구가 root 권한을 요청하지는 않습니다.

```sh
git clone https://github.com/craclog/pcie-l12-profiler.git
cd pcie-l12-profiler
adb devices

# L1.2 활성화 이미지로 부팅하고 동일한 워크로드를 실행한 뒤 안정화
python3 profiler.py collect --label L12-enabled --output results/enabled.json

# L1.2 비활성화 이미지로 교체하고 같은 조건에서 반복
python3 profiler.py collect --label L12-disabled --output results/disabled.json

python3 profiler.py compare \
  --enabled results/enabled.json \
  --disabled results/disabled.json \
  --output results/report.html
```

`results/report.html`을 브라우저에서 열면 비교 표와 시계열 그래프를 볼 수 있습니다. 같은 위치에 `report.csv`도 생성됩니다. 모든 차이는 **비활성화 − 활성화** 방향입니다.

`Metric comparison`의 **의미 / 해석** 열에서 각 지표의 정의, 단위와 해석상의 한계를 확인할 수 있습니다. PMU 비교 표에도 이벤트 설명을 표시합니다. 벤더 설정에 선택적으로 `"description": "노드의 의미"`를 넣으면 해당 지표의 설명으로 사용합니다.

기기 없이 결과 형태를 확인하려면 합성 데모를 실행하세요. 데모 값은 실제 측정값이 아니며 보고서에도 표시됩니다.

```sh
python3 profiler.py demo --output demo
python3 profiler.py idle-demo --output demo/idle-report.html
python3 -m unittest -v
```

## 설치 및 명령어

소스에서 바로 실행하거나, 가상환경에 CLI로 설치할 수 있습니다. 런타임 Python 의존성은 없습니다. 패키지 빌드에는 setuptools를 사용합니다.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
pcie-l12-profiler --help
```

설치 후 `pcie-l12-profiler`는 `python3 profiler.py`와 동일한 인자를 받습니다.

| 명령 | 용도 |
| --- | --- |
| `collect` | ADB를 통한 소프트웨어 카운터 수집 → JSON |
| `compare` | 활성화/비활성화 수집 결과 비교 → HTML + CSV |
| `pmu` | 별도 Simpleperf 측정 → 원본 텍스트 |
| `demo` | 합성 데이터와 예제 보고서 생성 |
| `idle-report` | Perfetto idle 이벤트 CSV → 코어별 timing diagram + 합계 CSV |
| `idle-demo` | 코어별 idle timing diagram 합성 예제 |
| `trace-capture` | Perfetto 통합 녹화·pull, 선택적 벤더 노드 샘플링 |
| `trace-report` | 원본 trace 자동 분석 → 공통 시간축 다중 인자 timing diagram + CSV |
| `trace-demo` | idle·클럭·실행 스레드·IRQ 등을 함께 보여주는 합성 예제 |

`collect`의 기본 측정 목표는 60초, 샘플 간격은 약 1초입니다. 보고서에는 실제 기기 uptime 기준의 측정 구간을 표시합니다.

- 여러 기기를 연결했다면 `--serial SERIAL`을 지정합니다.
- `--duration 60 --interval 5`처럼 측정 시간과 간격을 조절할 수 있습니다.
- `--duration 60 --interval 60`은 두 시점의 누적 카운터 비교에 적합합니다. 순간값 평균에는 적합하지 않습니다.
- `collect`는 기존 출력 파일이 있으면 중단합니다. `compare`, `pmu`, `demo`는 출력 파일을 덮어쓸 수 있으므로 실행별 경로를 사용하세요.

## 수집 지표

| 지표 | 출처 및 해석 |
| --- | --- |
| 코어별/전체 CPU busy, equivalent cores | `/proc/stat` 차이. idle과 iowait를 제외한 소프트웨어 사용률 |
| 주파수 policy별 CPU busy | policy에 속한 관측 코어의 평균. 물리 클러스터와 다를 수 있음 |
| 코어 idle 체류율·진입률 | `cpuidle/state*/time`, `usage`. 하드웨어 실제 체류를 보장하지 않음 |
| 주파수 체류 분포·평균 | `cpufreq/policy*/stats/time_in_state`. idle 구간도 포함 |
| 주파수 순간값 | `scaling_cur_freq`. 실제 동작 클럭을 보장하지 않음 |
| 문맥 전환·IRQ·softirq 발생률 | `/proc/stat`, 읽을 수 있는 경우 `/proc/interrupts` |
| PCIe L1.2·클러스터 idle·MIF/INT/DSU | 사용자가 설정한 벤더별 숫자 노드 |
| PMU cycles·instructions·IPC·stall | 별도의 Simpleperf 측정 결과 |

누락되거나 감소한 카운터는 0으로 대체하지 않고 제외합니다. Coverage는 유효 샘플이 차지하는 구간 비율이며 신뢰도나 하드웨어 체류율이 아닙니다. 샘플은 원자적으로 읽히지 않으며, CPU hotplug나 벤더 단위 차이를 확인해야 합니다. IRQ 수행 시간, 스레드 스케줄링, active 구간만의 클럭 분석은 별도의 Perfetto 추적이 필요합니다.

## 코어별 idle timing diagram

정확한 상태 전환 타임라인은 별도의 **Perfetto `power/cpu_idle` 이벤트**로 생성합니다. 각 코어에 Enable/Disable 두 줄을 표시하고 시간 구간 확대, 상태·진입 시각·체류 시간 조회를 지원합니다. 기존 1초 간격 `collect` 데이터에서 상태 전환을 추정하지 않습니다.

```sh
python3 profiler.py idle-demo --output demo/idle-report.html
```

`demo/idle-report.html`은 4코어 합성 예제입니다. 실제 측정은 [기록 → CSV 변환 → 상태 매핑 → 보고서 생성 안내](docs/idle-timeline.md)를 따르세요. deep idle 표시는 이미지/코어별로 검증한 상태에만 적용하며, 커널 idle 이벤트만으로 실제 하드웨어 power collapse를 확정할 수는 없습니다.

## 벤더 지표 설정

```sh
cp config.example.json config.local.json
# config.local.json의 경로를 검증된 읽기 전용 숫자 노드로 수정
python3 profiler.py collect --label L12-enabled \
  --config config.local.json --output results/enabled.json
```

예제의 `REPLACE_WITH_...`는 실제 경로가 아닙니다. 얻을 수 없는 지표는 삭제하세요. 두 이미지 모두 **같은 설정**으로 수집해야 비교할 수 있습니다.

- `gauge`: 구간 끝 샘플 × `scale`, 이후 구간 길이로 가중 평균
- `counter`: 누적값 차이 ÷ 경과 초 × `scale`

예를 들어 L1.2 누적 체류 시간이 마이크로초라면 `scale: 0.0001`로 체류율(%)을 계산합니다. ticks나 나노초 단위라면 환산값을 바꿔야 합니다. 여러 줄의 레지스터 덤프는 직접 지원하지 않습니다. root port와 endpoint의 L1.2 설정 및 실제 체류는 별도로 확인해야 합니다.

## PMU 별도 측정

PMU 측정 자체가 클럭과 deep idle에 영향을 줄 수 있어 소프트웨어 카운터 수집과 분리합니다. 같은 워크로드·시간·이벤트 그룹으로 각 이미지에서 반복하세요.

```sh
adb shell simpleperf list
python3 profiler.py pmu --output results/enabled-pmu.txt
# 비활성화 이미지에서 같은 조건으로 반복
python3 profiler.py pmu --output results/disabled-pmu.txt

python3 profiler.py compare \
  --enabled results/enabled.json --disabled results/disabled.json \
  --pmu-enabled results/enabled-pmu.txt --pmu-disabled results/disabled-pmu.txt \
  --output results/report.html
```

기본 이벤트는 `cpu-cycles,instructions`입니다. Simpleperf 버전에 따라 CSV 파싱이 되지 않을 수 있으며, 이 경우에도 원본 출력은 보고서에 포함합니다. IPC는 두 카운터의 PMU coverage가 모두 99% 이상일 때만 표시합니다. 서로 다른 코어 종류의 raw event를 동일하게 해석하지 마세요.

## 권장 실험 순서

1. 동일 보드, 카메라 모드·FPS·해상도, 밝기, 온도, 무선 상태, governor를 맞추고 L1.2 상태를 확인합니다.
2. 프로파일러의 영향을 확인할 baseline을 확보하고, 소프트웨어 카운터와 PMU는 별도 구간에서 측정합니다. ADB 읽기 자체도 CPU 부하를 만듭니다.
3. 이미지 순서를 번갈아 최소 5회 반복하고, 카메라 OFF 조건도 비교합니다. 현재 보고서는 두 실행을 비교하며 반복 측정에 대한 통계 검정은 제공하지 않습니다.
4. busy·instructions는 비슷하지만 idle이 달라지면 클러스터/전원 도메인을, instructions 없이 cycles만 늘면 stall·MMIO 지연을 조사합니다. CPU 지표가 같다면 다른 워크로드와 실제 하드웨어 전원 상태를 확인합니다. 상관관계만으로 인과관계를 확정하지 않습니다.

## 프로젝트 구성

```text
profiler.py                  수집·분석·보고서·CLI
idle_timeline.py             이벤트 기반 코어별 idle timing diagram
pcie_trace/                  Perfetto 수집·분석·공통 축 보고서와 UI 자산
config.example.json          벤더 지표 설정 예제 (플레이스홀더)
test_profiler.py             합성 데이터 기반 단위 테스트
test_idle_timeline.py        상태 전환·데이터 손실·경계 구간 검증
test_power_trace.py          통합 수집·분석·벤더 지표 정렬·통계 검증
tests/fixtures/              합성 ftrace와 native Perfetto protobuf 생성기
perfetto/                    idle 녹화 설정·내보내기 SQL·상태 매핑 예제
docs/idle-timeline.md         코어별 timing diagram 실측 절차
docs/power-timeline.md        Perfetto 통합 측정·시간 정렬·다중 인자 분석
pyproject.toml               패키지 및 CLI 설치 설정
README.md / README.en.md     한국어 / 영문 사용 안내
CONTRIBUTING.md              개발 및 기여 안내
.github/workflows/tests.yml  Python 버전별 자동 검증
```

실제 수집 데이터, 빌드 정보, IRQ 이름, 벤더 내부 경로와 기기 식별자는 공개 저장소에 올리지 마세요. `results/`, `demo/`, `config.local.json`과 생성된 JSON/HTML/CSV/텍스트는 기본적으로 Git에서 제외합니다. 커밋 전 `git diff --cached`를 확인하세요.

자세한 지표 해석과 Simpleperf 옵션은 [영문 안내](README.en.md)를 참고하세요.

## 참고 문서

- [Linux CPUIdle](https://docs.kernel.org/admin-guide/pm/cpuidle.html)
- [Linux CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html)
- [Linux proc filesystem](https://docs.kernel.org/filesystems/proc.html)
- [AOSP Simpleperf command reference](https://android.googlesource.com/platform/system/extras/+/main/simpleperf/doc/executable_commands_reference.md)
