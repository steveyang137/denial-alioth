"""Pin the same K40 trial, changing only the digest of the IPCR client."""
import hashlib
from pathlib import Path
import runpy


HERE = Path(__file__).resolve().parent
PR = runpy.run_path(str(HERE / "bundle_pr.py"))
PREVIOUS = "77bf31c8a0cde09e003e5c4d84d7aa5f7dd759db7390a2177225783b5e4a5ab0"
IPCR = "41f672614c0aee964f35c2192b87d5880f90e125862eaf7bcac254976f468140"


def iid3_library():
    source = PR["pr_library"]()
    if hashlib.sha256(source.encode()).hexdigest() != PREVIOUS or source.count(PR["IPCR"]) != 1:
        raise ValueError("unexpected prior trial")
    return source.replace(PR["IPCR"], IPCR)
