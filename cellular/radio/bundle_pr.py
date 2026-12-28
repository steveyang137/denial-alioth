"""Assemble a single supervised trial library. No SSH or reboot entry point."""
import hashlib
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
BASE = runpy.run_path(str(HERE / "bundle.py"))
FIRST = "afc21c31ee150636c8bae244ec9bbc70dff48d9b0be4125c48cae2ae1af68e06"
IPCR = "a7a92fee5585ef0663ece35ec5218dc2d231a31872bedc6924a8703a79d605a8"


def pr_library():
    # Keep the first trial's exact staging, cleanup and MHI ownership checks.
    # Drop the earlier query/activation methods before adding the new ones.
    original = BASE["radio_library"]()
    if hashlib.sha256(original.encode()).hexdigest() != FIRST:
        raise ValueError("original control trial changed")
    prelude = original[:original.index("    def wait_for_link(self):")]
    trial = original[original.index("RADIO_MODULES = "):]
    for key, replacement in (
            ("da46db8ba2395cfaf5a67cf02b823dd334d60bb62bb26e0e24aeef4a25841063", IPCR),
            ("def radio_once(modules):", "def pr_once(modules):"),
            ("    with ram_storage() as directory:",
             "    pr_protect()\n    with pr_prepare() as tree, ram_storage() as directory:\n"
             "        emit(phase='pr_verified', files=len(tree[1]), total_bytes=PR_BYTES)"),
            ("            with watch(directory) as handles:",
             "            pr_endpoint()\n            ensure(pr_receive() is None, 'stale_request')\n"
             "            with watch(directory) as handles, closing(PrService(*tree)) as service:"),
            ("                RadioTrial(handles, started).run()",
             "                PrTrial(handles, started, service).run()")):
        if trial.count(key) != 1:
            raise ValueError("unexpected trial template")
        trial = trial.replace(key, replacement)
    extras = [(HERE / name).read_text() for name in ("pr_files.py", "pr_service.py",
                                                      "reasons.py", "pr_probe.py")]
    return "\n".join([prelude, *extras, trial])
