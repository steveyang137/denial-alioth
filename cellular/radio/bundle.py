"""Build the local K40 no-SIM library. No USB or command-line entry point."""
import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
FW = HERE.parent / "firmware"
START = runpy.run_path(str(FW / "bundle.py"))


def radio_library():
    # Keep the exact board, partition, tmpfs and recovery checks from the
    # first AMSS run. Do not import its two-module run_once entry point.
    original = START["trial_library"]()
    if hashlib.sha256(original.encode()).hexdigest() != (
            "f151ee3c1562f38e6eaf17ca737da1876e091d306c325cd548eb4fb349a0dae1"):
        raise ValueError("K40 startup helpers changed")
    helpers = original[:original.index("def sample(ctrl):")]
    gate = original[original.index("def ready_amss("):original.index("def observe(")]
    core = original[original.index("CORE_PATH = "):original.index("def verify_modules(")]
    core += original[original.index("def core_module("):original.index("def run_once(")]
    return "\n".join((helpers, gate, core, (HERE / "qmi.py").read_text(),
                      (HERE / "probe.py").read_text(), (HERE / "trial.py").read_text()))
