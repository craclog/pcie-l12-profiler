# Repository guidance
- Keep the collector read-only. Do not toggle PCIe ASPM or device power settings.
- No third-party Python dependencies unless explicitly justified.
- Use elapsed-time normalized deltas, never treat unsupported metrics as zero.
- Keep vendor paths configurable; never commit real device traces, internal identifiers, measurements or proprietary source.
- Run `python3 -m unittest discover -s tests -v` and `python3 pcie_power.py demo` before changing the reporter.
- Clearly distinguish measured current from inferred activity, and synthetic demo from hardware captures.
