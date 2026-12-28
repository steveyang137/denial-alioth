"""Compose the physical-slot trial using the locked IID3 transfer and cleanup."""
import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
IID3 = runpy.run_path(str(HERE / "bundle_iid3.py"))
PREVIOUS = "c7b8099e9ef33666881becdd34d633aa2915a1f24565d4ad9700e7e997e78026"
IPCR = "a69788219ee8a9db9d621f236938717a1b619445fe9109457841006cbf7a3ad9"
EARLY = "ff634b16197e08b4cda087462329046b15fb795d7f18bb6c8b12f45d82b0e7f6"


def tray_library():
    source = IID3["iid3_library"]()
    if hashlib.sha256(source.encode()).hexdigest() != PREVIOUS:
        raise ValueError("unexpected IID3 library")
    # Keep one state machine and one entry point. Drop the earlier slot
    # policy and run loop but keep the same 24-request transport.
    start = source.index("    def inspect_slots(self):")
    end = source.index("RADIO_MODULES = ", start)
    source = "\n".join([source[:start], (HERE / "tray_probe.py").read_text(), source[end:]])
    for key, replacement in (
            (IID3["IPCR"], IPCR),
            ("def pr_decoded(", "def iid3_decoded("),
            ("                PrTrial(handles, started, service).run()",
             "                TrayTrial(handles, started, service).run()"),
            # Poll more often near the deadline without extending it.
            ("self.pause(0.2 if kind == \"scan\" else 0.05)",
             "self.pause(0.015 if end - self.elapsed() < 0.25 else "
             "0.2 if kind == \"scan\" else 0.05)")):
        if source.count(key) != 1:
            raise ValueError("unexpected tray template")
        source = source.replace(key, replacement)
    return source


def settled_library():
    """Defer the first fresh observation to t >= 45 s, with supervision."""
    source = tray_library()
    original = "for delay in (3, 2, 5):"
    if hashlib.sha256(source.encode()).hexdigest() != EARLY or source.count(original) != 1:
        raise ValueError("unexpected early trial")
    # Use the same PrTrial.pause() so file service, supply and AMSS checks
    # still run. Never wait on stale slot evidence or repeat an online request.
    return source.replace(original, "for delay in (max(3, 45 - self.elapsed()), 2, 5):")
