# Contributing

The project uses the attached PCIe L1.2 CPU Activity Compare v0.2 implementation. Source entry point: `pcie_power.py`; report renderer: `dashboard.py`; event analysis: `trace_analysis.py`. Python 3.9+ and the standard library are sufficient for offline work.

Follow [AGENTS.md](AGENTS.md). Before editing the reporter, run:

```sh
python3 -m unittest discover -s tests -v
python3 pcie_power.py demo
```

Open `demo-output/comparison.html` and check the per-core timeline, active-frequency distribution, cluster and PMU sections, and Korean metric explanations. The demo is synthetic. Actual device capture requires ADB and appropriate device permissions. Perfetto analysis additionally requires a compatible local Trace Processor executable.

Optional interoperability check with the official Trace Processor:

```sh
PCIE_TRACE_PROCESSOR=/path/to/trace_processor python3 -m unittest discover -s tests -p test_trace_processor.py -v
```

Keep metric definitions consistent with the new implementation: non-idle is not scheduler execution, all-cores-idle is not proof of hardware power gating, and raw PMU rates are not multiplexing-corrected. Missing values remain N/A. Verify source changes with the unit tests and synthetic demo; verify actual SoC behavior separately.

Commit source and synthetic fixtures only. Captures, internal identifiers, proprietary paths and local configuration must remain private. Review `git diff --cached` before pushing.
