"""Compose the no-scan status trial from the verified ninth K40 trial."""
import hashlib
from pathlib import Path
import runpy
import textwrap


HERE = Path(__file__).resolve().parent
POWER = runpy.run_path(str(HERE / "bundle_power.py"))
DWELL_SHA = "70fb14d7d89d5f335da9ea3bb1e6581fac5ea73aff2343d9d95290de7097d468"


def status_library():
    source = POWER["dwell_library"]()
    entry = "PowerTrial(handles, started, service).run()"
    if hashlib.sha256(source.encode()).hexdigest() != DWELL_SHA or source.count(entry) != 1:
        raise ValueError("unexpected dwell trial")
    # Keep the exact startup, mode transitions, dwell and fresh online pair,
    # including the original time budget gate. Drop the active scan and tail.
    source = source.replace(entry, "StatusTrial(handles, started, service).run()")
    run = source.index("    def run(self):", source.index("class PowerTrial(RamTrial):"))
    start = source.index("            self.wait_for_link()", run)
    end = source.index('            if mode == "online" and not self.blocked:', start)
    confirmation = textwrap.indent(textwrap.dedent(source[start:end]), "        ")
    return (source[:run] + "    def confirm_online(self):\n" + confirmation +
            "        return mode\n\n" + (HERE / "status_probe.py").read_text())
