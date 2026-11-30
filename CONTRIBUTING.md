# Contributing

Use Python 3.8 or newer. The collector and reports use only the Python standard library.

```sh
python3 -m unittest -v
python3 profiler.py demo --output demo
```

Open `demo/report.html` to check report changes. Tests and demo generation do not require a device or ADB. Device collection and Simpleperf behavior must be checked separately on an authorized Android test device.

Keep test fixtures synthetic. Before opening a pull request, review staged files for device identifiers, build fingerprints, proprietary paths, IRQ names, and real power measurements. Keep local configurations in `config.local.json` and captures in `results/`; both are ignored by Git.

For bug reports, include the command, host Python version, expected behavior, and a minimal synthetic reproduction. Remove device-specific details from logs before sharing them.
