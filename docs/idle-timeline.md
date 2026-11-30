# 코어별 CPU idle timing diagram

기존 `collect`는 약 1초 간격의 누적 카운터로 구간 체류율을 계산합니다. 상태 전환 시각은 복원할 수 없습니다. `idle-report`는 별도로 기록한 **Perfetto `power/cpu_idle` 이벤트**에서 코어별 timing diagram을 생성합니다.

- 각 코어에 L1.2 Enable / Disable 두 줄을 나란히 표시합니다.
- 각 trace의 시작을 0으로 맞춥니다. 서로 다른 실험의 같은 경과 시간이며, 두 trace의 이벤트가 동기화되었다는 뜻은 아닙니다.
- 확대·축소, 시간 범위 입력, 이전/다음 구간 이동을 지원합니다.
- 블록을 가리키거나 클릭하면 상태, 시작/끝 시각, 구간 체류 시간을 표시합니다.
- 전체 구간의 idle/deep idle 시간과 deep 진입 횟수를 HTML 표와 CSV로 출력합니다.

기기 없이 **합성 예제**를 볼 수 있습니다. 예제는 4코어, 1초 길이로 구성되며 실측 결과가 아닙니다.

```sh
python3 profiler.py idle-demo --output demo/idle-report.html
```

## 1. 별도의 60초 trace 기록

각 이미지에서 같은 워크로드와 온도 조건으로 실행합니다. Android 기기에서 Perfetto와 해당 ftrace 이벤트를 사용할 수 있어야 합니다. root가 필요한지는 빌드/기기 정책에 따릅니다. 이 프로젝트는 자동으로 root를 요청하지 않습니다.

```sh
mkdir -p results
# 활성화 이미지에서 워크로드를 안정화한 다음 실행
adb shell perfetto --txt -c - \
  -o /data/misc/perfetto-traces/l12-enabled.perfetto-trace < perfetto/idle.pbtxt
adb pull /data/misc/perfetto-traces/l12-enabled.perfetto-trace results/

# 비활성화 이미지에서 같은 조건으로 반복
adb shell perfetto --txt -c - \
  -o /data/misc/perfetto-traces/l12-disabled.perfetto-trace < perfetto/idle.pbtxt
adb pull /data/misc/perfetto-traces/l12-disabled.perfetto-trace results/
```

여러 기기를 연결했다면 모든 `adb` 명령에 `-s SERIAL`을 넣습니다. 출력 경로를 실행별로 바꿔 원본을 보존하세요. 이 단계는 Perfetto 녹화 세션을 시작하고 기기에 trace 파일을 기록합니다. CPU governor나 PCIe ASPM 설정을 쓰지는 않습니다. USB 연결과 tracing 자체도 idle에 영향을 주므로 외부 전류 baseline 측정과 구분하세요. 카메라 ON 등 suspend/hotplug가 없는 구간을 사용해야 합니다. `power/suspend_resume`도 기록하므로 원본 Perfetto UI에서 suspend가 없었는지 확인할 수 있습니다.

## 2. 이벤트 CSV로 내보내기

호스트에 [공식 Perfetto Trace Processor](https://perfetto.dev/docs/reference/trace-processor-cli)를 별도로 준비합니다. Python 패키지의 런타임 의존성은 아닙니다. 현재 Trace Processor CLI 기준:

```sh
trace_processor query --format csv -f perfetto/idle-events.sql \
  results/l12-enabled.perfetto-trace > results/enabled-idle.csv
trace_processor query --format csv -f perfetto/idle-events.sql \
  results/l12-disabled.perfetto-trace > results/disabled-idle.csv
```

구버전 `trace_processor_shell`은 `-q perfetto/idle-events.sql TRACE` 인터페이스를 사용할 수 있습니다. CSV 헤더가 `ts,cpu,state,trace_start_ns,trace_end_ns,data_loss`인지 확인하세요. Markdown 출력이나 행 수 제한을 사용하지 마세요. Perfetto UI에서도 같은 SQL을 실행하고 **전체** 결과를 CSV로 내보낼 수 있습니다.

빈 결과는 해당 이벤트가 지원되지 않거나 녹화 설정/권한에 문제가 있다는 의미일 수 있습니다. 코어가 idle에 들어가지 않았다고 단정하지 마세요. Trace Processor가 data loss를 보고하면 보고서 생성을 중단합니다. trace 버퍼/드레인 설정을 조정하고 재측정하세요. loss=0도 하드웨어 이벤트가 모두 관측되었다는 보장은 아닙니다.

## 3. deep idle 상태를 확인

`state0`, `state1`, `state2`의 의미는 드라이버마다 다릅니다. **가장 큰 번호나 이름에 deep이 들어간 상태를 자동으로 deep idle로 판단하지 않습니다.** 각 이미지/코어의 다음 노드와 플랫폼 문서를 확인하세요.

```text
/sys/devices/system/cpu/cpuN/cpuidle/stateM/name
/sys/devices/system/cpu/cpuN/cpuidle/stateM/desc
/sys/devices/system/cpu/cpuN/cpuidle/stateM/latency
/sys/devices/system/cpu/cpuN/cpuidle/stateM/residency
```

`latency`와 `residency`는 상태의 특성을 설명하는 값이며 실측 체류 시간이 아닙니다. 커널의 이벤트 번호와 sysfs 상태 인덱스가 대응하는지도 벤더 구현에서 확인해야 합니다.

```sh
cp perfetto/idle-states.example.json results/enabled-idle-states.json
cp perfetto/idle-states.example.json results/disabled-idle-states.json
```

각 파일에 코어별 실제 상태 이름을 넣고, deep idle로 검증한 상태만 `"deep": true`로 변경합니다. 예제의 모든 `deep` 값은 기본적으로 false입니다. 코어별 상태가 다를 수 있으므로 `cpu1`, `cpu2` 등을 각각 추가합니다. 매핑 없이도 상태 번호별 타임라인을 볼 수 있지만, Deep 합계는 N/A로 남습니다.

## 4. 비교 보고서 생성

```sh
python3 profiler.py idle-report \
  --enabled results/enabled-idle.csv \
  --disabled results/disabled-idle.csv \
  --state-map-enabled results/enabled-idle-states.json \
  --state-map-disabled results/disabled-idle-states.json \
  --cpus 0,1,2,3,4,5,6,7 \
  --output results/idle-report.html
```

`--cpus`에는 실제 기기의 코어 번호를 넣으세요. 이벤트가 없는 코어도 Unknown으로 표시할 수 있습니다. 생략하면 이벤트/매핑에 등장한 코어만 표시합니다. 두 state-map 옵션은 선택사항입니다. `results/idle-report.html`은 외부 라이브러리나 네트워크 없이 브라우저에서 열 수 있으며, 같은 위치의 CSV에 전체 구간 합계를 저장합니다. 출력 파일은 덮어쓸 수 있지만 입력 CSV/매핑과 같은 경로는 거부합니다.

## 해석의 한계

- **Not idle**은 idle exit 이벤트 이후를 뜻합니다. 실행 중인 스레드나 CPU 사용률을 뜻하지 않습니다. state 0도 idle 상태이며, exit 값은 4294967295(또는 -1)입니다.
- 첫 이벤트 이전은 Unknown입니다. 이벤트가 없는 코어도 Unknown이며 offline이라고 추측하지 않습니다.
- 마지막 이벤트부터 trace 끝까지는 마지막 관측 상태를 이어 표시합니다. 해당 상태의 실제 복귀 시각은 알 수 없습니다.
- 연속 구간은 누락 없는 이벤트 스트림을 전제로 합니다. CPU hotplug/suspend 전후에 상태가 이벤트 없이 바뀌었다면 정확히 복원할 수 없습니다. 해당 구간은 제외하거나 원본 trace를 검토하세요.
- 전체 trace에서 1픽셀보다 짧은 상태는 분리해 볼 수 없습니다. 확대해서 확인하세요. 합계는 픽셀 너비가 아닌 원본 timestamp로 계산합니다.
- **커널이 idle을 요청한 것과 하드웨어가 실제 deep idle에 체류한 것은 다릅니다.** 코어 idle만으로 클러스터/DSU/전원 도메인의 power collapse를 확정할 수 없습니다. 벤더 하드웨어 체류 카운터를 함께 확인하세요.

참고: [Perfetto CPU frequency and idle states](https://perfetto.dev/docs/data-sources/cpu-freq), [Linux CPUIdle](https://docs.kernel.org/admin-guide/pm/cpuidle.html).
