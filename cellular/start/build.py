#!/usr/bin/env python3
"""Rebuild and exercise the two K40 RAM-only X55M startup modules."""
import argparse
import gzip
import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STACK = runpy.run_path(str(HERE.parent / "x55/build.py"))
VM = STACK["LIFE"]["VM"]
require, pinned, digest = (STACK[key] for key in ("require", "pinned", "digest"))
OUTPUT = ROOT / "out/alioth-x55-start-v1"
BOOT = ROOT / "out/alioth-x55-boot-v1/alioth-7.2.0-x55-boot-v1.img"
BOOT_SHA = "624006e0edab2485ca114294a348401a6da51155e8b489c76a4e24ea2f9655c5"
MODULES = ("alioth_x55_pci", "alioth_sahara")


def plan(work, kernel):
    """Keep the pinned Linux PCI helpers and only the two Sahara channel pairs."""
    STACK["sources"](work, kernel)
    ext = work / "ext"
    raw = (ext / "profile.inc").read_text()
    host = (ext / "host.inc").read_text()
    profile = (raw[:raw.index('\tMHI_CHANNEL_CONFIG_UL(20, "IPCR"')] +
               raw[raw.index("};\n\nstatic struct mhi_event_config mhi_qcom_sdx55m_events"):
                   raw.index("\t/* Keep the RFC ring numbering")] +
               "\tMHI_EVENT_CONFIG_SW_DATA(1, 256),\n" +
               raw[raw.index("};\n\nstatic const struct mhi_controller_config mhi_qcom_sdx55m_config"):])
    # This timeout bounds a single MHI command, not the whole image transfer.
    profile = profile.replace(".timeout_ms = 120000,", ".timeout_ms = 15000,")
    require(profile.count(".timeout_ms = 15000,") == 1 and
            re.findall(r'\tMHI_CHANNEL_CONFIG_\w+\((\d+), "(\w+)", \d+, 1\)', profile) ==
            [("2", "SAHARA"), ("3", "SAHARA"), ("10", "SAHARA_EFS"), ("11", "SAHARA_EFS")] and
            re.findall(r'\tMHI_EVENT_CONFIG_(\w+)\((\d+),', profile) == [("CTRL", "0"), ("SW_DATA", "1")],
            "unexpected boot channels")
    pci = (host[host.index("static int mhi_pci_read_reg"):host.index("static void mhi_pci_status_cb")] +
           host[host.index("static int mhi_pci_claim"):host.index("static void mhi_pci_recovery_work")])
    internal = pinned(kernel / "src" / STACK["MHI"] / "internal.h",
                      "420483b10675646d44e1e292740675b142e65e86bfc7ebec6b629d66254231d5").read_text()
    for macro in ("MHI_PM_FW_DL_ERR", "MHI_PM_IN_ERROR_STATE"):
        line, = (s for s in internal.splitlines() if s.startswith("#define " + macro))
        pci += line + "\n"
    (ext / "profile.inc").write_text(profile)
    (ext / "pci.inc").write_text(pci)
    shutil.copyfile(HERE / "controller.c", ext / "controller.c")
    subprocess.run(["patch", "--batch", "--fuzz=0", "--forward", "--silent", "-p1"],
                   cwd=ext, input=(HERE / "sahara.patch").read_bytes(), check=True, timeout=10)
    shutil.copyfile(STACK["HERE"] / "test-match.c", ext / "test_match.c")
    (ext / "Kbuild").write_text("obj-m := alioth_x55_pci.o alioth_sahara.o test_match.o\n"
                                "alioth_x55_pci-y := controller.o\n")
    return {name: digest((ext / name).read_bytes()) for name in
            ("profile.inc", "pci.inc", "alioth_sahara.c", "controller.c", "selector.h")}


def validate(work):
    ext = work / "ext"
    info = STACK["modinfo"]
    exports = {r.split()[1] for r in (work / "obj/Module.symvers").read_text().splitlines()}
    require({r.split()[1] for r in (ext / "Module.symvers").read_text().splitlines()}
            == {"alioth_sahara_abort"}, "unexpected inter-module exports")
    files = {}
    for name in MODULES:
        path = ext / (name + ".ko")
        data = path.read_bytes()
        symbols = {r.split()[-1] for r in Path(str(path) + ".imports").read_text().splitlines()}
        controller = name == "alioth_x55_pci"
        extra = {"alioth_sahara_abort"} if controller else set()
        dependencies = {"mhi", "alioth_sahara"} if controller else {"mhi"}
        require(symbols and symbols - exports == extra and ".text" in STACK["PANEL"]["elf_sections"](data)
                and info(path, "name") == name and set(info(path, "depends").split(",")) == dependencies
                and info(path, "vermagic") == "7.2.0 SMP preempt mod_unload aarch64",
                "module ABI mismatch: " + name)
        require(b"boot_status\0" in data and b"qcom/sdx55m/sbl1.mbn\0" in data and
                not any(label in data for label in (b"IPCR\0", b"IP_HW0\0", b"DIAG\0", b"foxconn",
                        b"firehose", b"mhi-pci-generic", b"mhi_sync_power_up", b"pci_try_reset_function")),
                "unexpected trial functionality")
        if controller:
            require(info(path, "alias") == STACK["PCI_ALIAS"] and
                    info(path, "parmtype") == "alioth_sdx55m:bool" and
                    {"mhi_get_exec_env", "mhi_async_power_up", "mhi_power_down"} <= symbols and
                    all(v + b"\0" in data for v in (b"denial,x55-boot", b"qcom,flashless",
                        b"aspm-no-l0s", b"alioth-x55-pci", b"SAHARA", b"SAHARA_EFS")),
                    "invalid controller profile")
        else:
            require(set(info(path, "alias").splitlines()) == {"mhi:SAHARA", "mhi:SAHARA_EFS"} and
                    "request_firmware_direct" in symbols, "invalid Sahara client")
        files[path.name] = data
    return files


def exercise(work, kernel, files, stock):
    obj = work / "obj"
    ext = work / "ext"
    stage = work / ("daily" if stock else "rebuilt")
    stage.mkdir()
    core = "mhi.ko.zst" if stock else "mhi.ko"
    payload = {**files, core: STACK["dependencies"](obj, stock)[core],
               "test_match.ko": (ext / "test_match.ko").read_bytes(),
               "init": (ext / "init").read_bytes()}
    listing = ["dir /dev 0755 0 0", "dir /sys 0555 0 0", "dir /x55-guest-only 0555 0 0",
               "nod /dev/console 0600 0 0 c 5 1"]
    for name, data in sorted(payload.items()):
        (stage / name).write_bytes(data)
        listing.append(f"file /{name} {name} 0500 0 0")
    (stage / "init.list").write_text("\n".join(listing) + "\n")
    tool = "usr/gen_init_cpio"
    raw = subprocess.check_output([pinned(obj / tool, STACK["PINS"][tool]),
                                   "-t", "1787961600", "init.list"], cwd=stage, timeout=10)
    ramdisk = stage / "guest.gz"
    image = gzip.compress(raw, compresslevel=1, mtime=0)
    ramdisk.write_bytes(image)
    path = STACK["IMAGE"]
    pinned(VM["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    args = VM["qemu_command"](pinned(kernel / "obj" / path, STACK["PINS"][path]), ramdisk)
    require(args[-2] == "-append", "missing guest command line")
    args[-1] += " module_blacklist=mhi_pci_generic firmware_class.path=/run/alioth-x55"
    guest = subprocess.run(args, cwd=stage, timeout=70, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                           env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(VM["VM"] / "lib")})
    log = guest.stdout
    require(guest.returncode == 0 and [s for s in log.splitlines() if s.startswith("PASS ")] ==
            ["PASS selector 65536 combinations, 25 single changes", "PASS default gate N, no binding",
             "PASS enabled parameter still requires K40", "PASS status, no endpoints, unload"] and
            log.count("reboot: Power down") == 1 and not re.search(
                r"FAIL|BUG:|WARNING:|Oops:|Kernel panic|Unknown symbol|Call trace:|KASAN:|unbalanced", log),
            log[-2500:])
    print(f"PASS {kernel.name} {core} default and enabled parameters, status, no endpoints", flush=True)
    return digest(image)


def build(kernel):
    pinned(BOOT, BOOT_SHA)
    with tempfile.TemporaryDirectory(dir=STACK["BUILD"], prefix="alioth-x55-start-") as tmp:
        work = Path(tmp)
        sources = plan(work, kernel)
        STACK["compile_modules"](work, kernel)
        files = validate(work)
        ext = work / "ext"
        shutil.copyfile(HERE / "init.c", ext / "init.c")
        shutil.copyfile(STACK["HERE"] / "test-selector.c", ext / "test-selector.c")
        STACK["PANEL"]["sandbox"](ext, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                                  "-static", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2",
                                  "init.c", "test-selector.c", "-o", "init")
        guests = {name: exercise(work, kernel, files, stock)
                  for name, stock in (("daily", True), ("rebuilt", False))}
        manifest = {"format": "alioth-x55-start-v1", "kernel": "7.2.0", "boot_sha256": BOOT_SHA,
                    "channels": {"SAHARA": [2, 3], "SAHARA_EFS": [10, 11]}, "firmware_included": False,
                    "default_enabled": False, "network_channels": [], "sources_sha256": sources,
                    "modules_sha256": {key: digest(data) for key, data in files.items()},
                    "guests_sha256": guests}
        files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        files["SHA256SUMS"] = STACK["sums"](files)
        return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true")
    action.add_argument("--test", action="store_true")
    args = parser.parse_args()
    a, b = (build(k) for k in STACK["KERNELS"])
    require(a == b, "independent startup modules differ")
    if not args.test:
        STACK["publish"](OUTPUT, a, args.check)
    print(a["SHA256SUMS"].decode(), end="")


if __name__ == "__main__":
    main()
