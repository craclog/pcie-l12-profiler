# Contributing

Use Python 3.8 or newer. The collector and reports use only the Python standard library.

```sh
python3 -m unittest -v
python3 profiler.py demo --output demo
python3 profiler.py idle-demo --output demo/idle-report.html
python3 profiler.py trace-demo --output demo/power-report.html
```

Open `demo/report.html` to check report changes. Tests and demo generation do not require a device or ADB. Device collection and Simpleperf behavior must be checked separately on an authorized Android test device.

For idle timeline changes, open `demo/idle-report.html` and verify time-window controls, zoom, and block details. Preserve unknown boundaries and per-image state mapping; do not infer deep hardware residency from a state number. The CSV contract and Perfetto configuration are in `perfetto/`.

For integrated Perfetto changes, check `demo/power-report.html`: shared cursor, core/image filters, drag zoom and selected-window totals. UI assets in `pcie_trace/assets/` must be included in the wheel and inlined into the standalone report. Keep native trace extraction in one Trace Processor invocation. Optional native-protobuf integration test:

```sh
PCIE_TRACE_PROCESSOR=/path/to/trace_processor python3 -m unittest -v test_power_trace.TraceProcessorIntegrationTests
```

The fixture generator uses only synthetic data and the public Perfetto wire schema. Device permissions, event availability and hardware behavior still require testing on the intended device.

Keep test fixtures synthetic. Before opening a pull request, review staged files for device identifiers, build fingerprints, proprietary paths, IRQ names, and real power measurements. Keep local configurations in `config.local.json` and captures in `results/`; both are ignored by Git.

For bug reports, include the command, host Python version, expected behavior, and a minimal synthetic reproduction. Remove device-specific details from logs before sharing them.
