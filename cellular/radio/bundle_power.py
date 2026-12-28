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


def dwell_library():
    """Wait one more minute before the two final, fresh online observations."""
    source = power_library()
    previous = "fbf0e2969b2c044745637d6be5fdb26a6d4190d32c00b46819258d8a18682358"
    check = 'self.paired_mode((2, 5), ("online",))'
    if hashlib.sha256(source.encode()).hexdigest() != previous or source.count(check) != 1:
        raise ValueError("unexpected power trial")
    # paired_mode clears previous samples before waiting. PrTrial.pause
    # continues file service, AMSS checks and supply supervision throughout.
    return source.replace(check, 'self.paired_mode((62, 5), ("online",))')
