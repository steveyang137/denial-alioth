"""Reuse the RAM trial with a second line of aggregate file transport counters."""
import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
RAM = runpy.run_path(str(HERE / "bundle_ram.py"))
PREVIOUS = "e7547c2efb8fcdd2b2f606c0f6981c48ce98dbf11dc38a6aa5909ebe704dc5bb"
IPCR = "f44ce36ced0152c5b9a787b8714cac251221e6e2d3ecf39c891dac87e447203c"


def flow_library():
    source = RAM["ram_library"]()
    if hashlib.sha256(source.encode()).hexdigest() != PREVIOUS:
        raise ValueError("unexpected RAM library")
    for original, replacement in (
            (RAM["IPCR"], IPCR),
            ("def ram_stats():\n    raw = status(RAM_STATS)", "def parse_ram_counts(raw):")):
        if source.count(original) != 1:
            raise ValueError("unexpected RAM trial template")
        source = source.replace(original, replacement)
    return source + "\n" + (HERE / "flow_probe.py").read_text()
