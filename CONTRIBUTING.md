# Contributing

Use Python 3.8 or newer. The collector and reports use only the Python standard library.

```sh
python3 -m unittest -v
python3 profiler.py demo --output demo
python3 profiler.py idle-demo --output demo/idle-report.html
```

Open `demo/report.html` to check report changes. Tests and demo generation do not require a device or ADB. Device collection and Simpleperf behavior must be checked separately on an authorized Android test device.

For idle timeline changes, open `demo/idle-report.html` and verify time-window controls, zoom, and block details. Preserve unknown boundaries and per-image state mapping; do not infer deep hardware residency from a state number. The CSV contract and Perfetto configuration are in `perfetto/`.

Keep test fixtures synthetic. Before opening a pull request, review staged files for device identifiers, build fingerprints, proprietary paths, IRQ names, and real power measurements. Keep local configurations in `config.local.json` and captures in `results/`; both are ignored by Git.

For bug reports, include the command, host Python version, expected behavior, and a minimal synthetic reproduction. Remove device-specific details from logs before sharing them.
