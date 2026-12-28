"""Compose the one-shot, temporary low-power trial from the locked flow build."""
import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
FLOW = runpy.run_path(str(HERE / "bundle_flow.py"))
PREVIOUS = "052e9f0cf0598d1a9c82edb9211aeadc79cf1610634d3aeeaca3c4a2b4814d1a"
IPCR = "620f2a4c7c1e68a4605228f32c26c3026e549c2877f348ebfba8f33b47021c52"


def power_library():
    source = FLOW["flow_library"]()
    if hashlib.sha256(source.encode()).hexdigest() != PREVIOUS:
        raise ValueError("unexpected flow library")
    for key, value in (
            (FLOW["IPCR"], IPCR),
            ("answers <= sent <= 24", "answers <= sent <= 27"),
            ("self.txn < 24", "self.txn < 27"),
            ('8 if kind == "enable" else 3', '8 if kind in ("enable", "lower") else 3'),
            ("RamTrial(handles, started, service).run()", "PowerTrial(handles, started, service).run()")):
        if source.count(key) != 1:
            raise ValueError("unexpected flow trial template")
        source = source.replace(key, value)
    return source + "\n" + (HERE / "power_probe.py").read_text()
