"""Compose the two-object service with the pinned 45-second dual-slot trial."""
import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
TRAY = runpy.run_path(str(HERE / "bundle_tray.py"))
PREVIOUS = "19dfcf8a20bd96de8cbf983e629cb3bea010cb8c83c27181b412f4fe796eeadd"
IPCR = "a7284c05e02387ca51e5fd14cc221640fb99c17b0e2e75747a1e9454fc711c67"
SERVICE = "8cb5d078b82c01a8dd47aeb5272f75d16045294e679be737392b18ac9c1ab69d"


def ram_library():
    source = TRAY["settled_library"]()
    service = (HERE / "ram_service.py").read_text()
    if (hashlib.sha256(source.encode()).hexdigest() != PREVIOUS or
            hashlib.sha256(service.encode()).hexdigest() != SERVICE):
        raise ValueError("unexpected service or trial template")
    extra = "\n".join([service, (HERE / "ram_probe.py").read_text(), "RADIO_MODULES = "])
    for key, replacement in (
            (TRAY["IPCR"], IPCR),
            ("    pr_protect()\n    with pr_prepare()", "    ram_protect()\n    with pr_prepare()"),
            ("    pr_protect()\n    with open_source(", "    ram_protect()\n    with open_source("),
            ("closing(PrService(*tree))", "ram_managed(*tree)"),
            ("                TrayTrial(handles, started, service).run()",
             "                RamTrial(handles, started, service).run()"),
            ("RADIO_MODULES = ", extra)):
        if source.count(key) != 1:
            raise ValueError("unexpected RAM trial template")
        source = source.replace(key, replacement)
    return source
