"""Build the power4 service from the reviewed, transport-free no-scan library."""
import ast
import hashlib
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "out/alioth-x55-live-v1"
PREVIOUS = "7fd7f559c044840054b0fb7a7f934bd1d336788850c0595b233996670bbc7a33"
LOCK = "f71904e209d30a2f4f9b666fad46669b443bf532f6164c8d21161b72787804eb"
STACK = ("alioth_x55_board.ko", "alioth_sahara.ko", "alioth_ipcr.ko", "alioth_x55_pci.ko")


def pinned_modules():
    sums = (OUT / "SHA256SUMS").read_bytes()
    if hashlib.sha256(sums).hexdigest() != LOCK:
        raise ValueError("wrong power4 module release")
    hashes = dict(line.split("  ")[::-1] for line in sums.decode("ascii").splitlines())
    files = {}
    for name in STACK:
        p = OUT / name
        blob = p.read_bytes()
        if p.resolve() != p or hashlib.sha256(blob).hexdigest() != hashes[name]:
            raise ValueError("incorrect module " + name)
        files[name] = blob
    return files


def _daily_base():
    original = runpy.run_path(str(HERE.parent / "radio/bundle_status.py"))["status_library"]()
    if hashlib.sha256(original.encode()).hexdigest() != PREVIOUS:
        raise ValueError("unrecognized no-scan library")
    # Remove the old entry points. Keep the verified payload parsing, fixed
    # partition geometry, RAM controls and initial double-observation policy.
    keep = {"RadioTrial": {"__init__", "elapsed"}, "PrTrial": {"__init__"},
            "TrayTrial": {"__init__", "inhibit", "inspect_slots", "registration"},
            "RamTrial": set(), "PowerTrial": {"__init__", "paired_mode", "confirm_online"}}
    discard = {"trial_gates", "inspect_active", "pr_daily", "pr_once", "radio_verify",
               "status_drawn", "status_publish", "emit", "radio_status"}
    lines = original.splitlines(keepends=True)

    def drop(node):
        start = min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", ())])
        for i in range(start - 1, node.end_lineno):
            lines[i] = ""

    for node in ast.parse(original).body:
        if isinstance(node, ast.ClassDef) and node.name in keep:
            for method in node.body:
                if isinstance(method, ast.FunctionDef) and method.name not in keep[node.name]:
                    drop(method)
        elif isinstance(node, ast.FunctionDef) and node.name in discard:
            drop(node)
        elif isinstance(node, ast.Assign) and any(isinstance(n, ast.Name) and n.id == "RADIO_MODULES"
                                                   for n in node.targets):
            drop(node)
        elif isinstance(node, ast.ClassDef) and node.name == "StatusTrial":
            drop(node)
    base = "".join(lines)
    for needle, replacement, count in (
        ("    handset(trial=True)", "    attached_board()", 2),
        ("    supply()\n", "    operating_supply()\n", 3),
        ('STATUS_DIR = "alioth-x55-status"', 'STATUS_DIR = "alioth-x55-live"', 1),
        ("def supply():", "def usb_supply():", 1),
        # The old 405 s trial reserved 315 s for a network scan. This
        # service never scans. Bound initial confirmation independently.
        ("self.elapsed() >= PR_LIMIT - 315", "self.elapsed() >= 175", 1),
    ):
        if base.count(needle) != count:
            raise ValueError("source drift " + needle)
        base = base.replace(needle, replacement)
    return base + "\nStatusTrial = PowerTrial\n"


def library():
    pieces = [_daily_base()]
    for name in ("monitor.py", "policy.py", "runtime.py"):
        pieces.append((HERE / name).read_text())
    source = "\n".join(pieces)
    compile(source, "x55-live", "exec")
    return source
