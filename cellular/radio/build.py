#!/usr/bin/env python3
"""Build and exercise the K40 X55M control-only trial without a device."""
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
START = runpy.run_path(str(HERE.parent / "start/build.py"))
STACK = START["STACK"]
require, pinned, digest = (START[k] for k in ("require", "pinned", "digest"))
OUTPUT = ROOT / "out/alioth-x55-radio-v1"
BOOT = START["BOOT"]
BOOT_SHA = "624006e0edab2485ca114294a348401a6da51155e8b489c76a4e24ea2f9655c5"
MODULES = ("alioth_sahara", "alioth_ipcr", "alioth_x55_pci")
SAHARA_SHA = "6875ad9130f5aca1ba2e0427ecf26f647e85364e5304e4da5822f198013ecef2"
# Pin the effective sources from the successful RAM boot. The previous output
# directory is not needed to build this variant.
START_SOURCES = {
    "profile.inc": "23db9f3dfa3f8413cf622e25794700eb629c565fa01043713feb5e5c76a77036",
    "pci.inc": "09ed626ab2d80a39af8c59cc9ef6db8bfd9a04fe83dac60c0f5cbd207a8644d2",
    "alioth_sahara.c": "9f9eac5bd89bb46ce6dda06cf3ff4026306a08e4ae0a9000f2badc81b44ce18c",
    "controller.c": "2dae73e3575d96bd4b155e956ea90551454d017f0bacfef19af10a4a149f7290",
    "selector.h": "f45472b0b2a79732549d521dbc4e52cd322aa1e0af2f87d40c7c98b63d5d73e4",
}


def plan(work, kernel):
    """Restore just channels 20/21 under a name that stock qrtr-mhi never binds."""
    base = START["plan"](work, kernel)
    require(base == START_SOURCES, "startup profile, gate or firmware client changed")
    ext = work / "ext"
    profile = ext / "profile.inc"
    raw = profile.read_text()
    tail = '\tMHI_CHANNEL_CONFIG_DL_WAKE(11, "SAHARA_EFS", 64, 1),\n'
    ring = "\tMHI_EVENT_CONFIG_SW_DATA(1, 256),\n"
    require(raw.count(tail) == raw.count(ring) == 1, "unexpected startup layout")
    raw = raw.replace(tail, tail + '\tMHI_CHANNEL_CONFIG_UL(20, "X55_IPCR", 64, 2),\n'
                      '\tMHI_CHANNEL_CONFIG_DL(21, "X55_IPCR", 64, 2),\n')
    profile.write_text(raw.replace(ring, ring + "\tMHI_EVENT_CONFIG_SW_DATA(2, 256),\n"))
    for name in ("alioth_ipcr.c", "ipcr-wire.h"):
        shutil.copyfile(HERE / name, ext / name)
    with (ext / "Kbuild").open("a") as output:
        output.write("obj-m += alioth_ipcr.o\n")
    return {name: digest((ext / name).read_bytes())
            for name in (*base, "alioth_ipcr.c", "ipcr-wire.h", "Kbuild")}


def validate(work):
    ext = work / "ext"
    info = STACK["modinfo"]
    exports = {r.split()[1] for r in (work / "obj/Module.symvers").read_text().splitlines()}
    require([r.split()[1] for r in (ext / "Module.symvers").read_text().splitlines()]
            == ["alioth_sahara_abort"], "unexpected inter-module exports")
    require({p.stem for p in ext.glob("*.ko")} == {*MODULES, "test_match"}, "extra module")
    files = {}
    for name in MODULES:
        path = ext / (name + ".ko")
        data = path.read_bytes()
        sections = STACK["PANEL"]["elf_sections"](data)
        labels = {s for k, v in sections.items() if k.startswith(".rodata") for s in v.split(b"\0")}
        imports = {r.split()[-1] for r in Path(str(path) + ".imports").read_text().splitlines()}
        pci = name == "alioth_x55_pci"
        extra = {"alioth_sahara_abort"} if pci else set()
        deps = {"mhi", "alioth_sahara"} if pci else {"mhi"}
        require(imports and imports - exports == extra and ".text" in sections
                and info(path, "name") == name and set(info(path, "depends").split(",")) == deps
                and info(path, "vermagic") == "7.2.0 SMP preempt mod_unload aarch64",
                "module ABI mismatch: " + name)
        require(labels.isdisjoint({b"IPCR", b"IP_HW0", b"DIAG", b"mhi-pci-generic"}) and
                not any(s.startswith(("qrtr_", "rmnet_", "register_netdev", "pci_try_reset_function",
                                      "mhi_sync_power_up")) for s in imports), "unexpected control profile")
        if pci:
            require(info(path, "alias") == STACK["PCI_ALIAS"] and
                    info(path, "parmtype") == "alioth_sdx55m:bool" and
                    {"mhi_get_exec_env", "mhi_async_power_up", "mhi_power_down"} <= imports and
                    {b"denial,x55-boot", b"qcom,flashless", b"aspm-no-l0s", b"alioth-x55-pci",
                     b"qcom/sdx55m/sbl1.mbn", b"boot_status", b"SAHARA", b"SAHARA_EFS",
                     b"X55_IPCR"} <= labels, "invalid PCI controller")
        elif name == "alioth_sahara":
            require(digest(data) == SAHARA_SHA, "startup firmware module changed")
        else:
            require(not info(path, "alias") and not info(path, "parmtype") and
                    {b"X55_IPCR", b"link_status", b"query", b"alioth_ipcr"} <= labels and
                    {"__mhi_driver_register", "mhi_driver_unregister", "mhi_prepare_for_transfer",
                     "mhi_queue_buf"} <= imports and
                    not any("request_firmware" in s for s in imports), "unexpected IPCR client")
        files[path.name] = data
    return files


def guest_init(ext, *, source=HERE / "init.c"):
    # Reuse the PID 1 file and module helpers and the same selector assertions.
    template = pinned(START["HERE"] / "init.c",
                      "544511cd612bebef14b9f24457c3a2ff2c5aace1f095d78d2136fc69e78f6c88")
    (ext / "start-init.h").write_text(template.read_text().split("int main(void)", 1)[0])
    shutil.copyfile(source, ext / "init.c")
    shutil.copyfile(STACK["HERE"] / "test-selector.c", ext / "test-selector.c")
    STACK["PANEL"]["sandbox"](ext, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                              "-static", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-O2",
                              "init.c", "test-selector.c", "-o", "init")


def check_guest(code, log):
    # The serial console can insert this one expected printk between PID 1's
    # selector text and its newline. Leave every other kernel line intact.
    plain, notices = re.subn(
        r"\[ *[0-9]+\.[0-9]{6}\] alioth_sahara: loading out-of-tree module taints kernel\.\n",
        "", log)
    expected = ["PASS selector 65536 combinations, 25 single changes", "PASS default gate N, no binding",
                "PASS enabled parameter still requires K40", "PASS status, no endpoints, unload"]
    require(code == 0 and notices <= 1 and
            [line for line in plain.splitlines() if line.startswith("PASS ")] == expected and
            plain.count("reboot: Power down") == 1 and plain.index("reboot: Power down") > plain.index(expected[-1])
            and not re.search(r"FAIL|BUG:|WARNING:|Oops:|Kernel panic|Unknown symbol|Call trace:|"
                              r"disagrees about version|KASAN:|unbalanced", plain), log[-2500:])


def exercise(work, kernel, files, stock):
    """Keep the startup guest format, validating the control client's own output."""
    vm = START["VM"]
    obj, ext = work / "obj", work / "ext"
    stage = work / ("daily" if stock else "rebuilt")
    stage.mkdir()
    core = "mhi.ko.zst" if stock else "mhi.ko"
    require(set(files) == {n + ".ko" for n in MODULES}, "unexpected guest payload")
    payload = {**files, core: STACK["dependencies"](obj, stock)[core],
               "test_match.ko": (ext / "test_match.ko").read_bytes(), "init": (ext / "init").read_bytes()}
    rows = ["dir /dev 0755 0 0", "dir /sys 0555 0 0", "dir /x55-guest-only 0555 0 0",
            "nod /dev/console 0600 0 0 c 5 1"]
    for name, data in sorted(payload.items()):
        (stage / name).write_bytes(data)
        rows.append(f"file /{name} {name} 0500 0 0")
    (stage / "init.list").write_text("\n".join(rows) + "\n")
    tool = "usr/gen_init_cpio"
    raw = subprocess.check_output([pinned(obj / tool, STACK["PINS"][tool]),
                                   "-t", "1787961600", "init.list"], cwd=stage, timeout=10)
    ramdisk = stage / "guest.gz"
    image = gzip.compress(raw, compresslevel=1, mtime=0)
    ramdisk.write_bytes(image)
    path = STACK["IMAGE"]
    pinned(vm["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    args = vm["qemu_command"](pinned(kernel / "obj" / path, STACK["PINS"][path]), ramdisk)
    require(args[-2] == "-append", "missing guest command line")
    args[-1] += " module_blacklist=mhi_pci_generic firmware_class.path=/run/alioth-x55"
    guest = subprocess.run(args, cwd=stage, timeout=70, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                           env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(vm["VM"] / "lib")})
    check_guest(guest.returncode, guest.stdout)
    print(f"PASS {kernel.name} {core} default and enabled parameters, status, no endpoints", flush=True)
    return digest(image)


def build(kernel):
    pinned(BOOT, BOOT_SHA)
    with tempfile.TemporaryDirectory(dir=STACK["BUILD"], prefix="alioth-x55-radio-") as temp:
        work = Path(temp)
        sources = plan(work, kernel)
        STACK["compile_modules"](work, kernel)
        files = validate(work)
        guest_init(work / "ext")
        guests = {mode: exercise(work, kernel, files, stock)
                  for mode, stock in (("daily", True), ("rebuilt", False))}
        manifest = {
            "format": "alioth-x55-radio-v1", "kernel": "7.2.0", "boot_sha256": BOOT_SHA,
            "channels": {"SAHARA": [2, 3], "SAHARA_EFS": [10, 11], "X55_IPCR": [20, 21]},
            "firmware_included": False, "default_enabled": False, "network_channels": [],
            "system_qrtr": False, "sources_sha256": sources,
            "modules_sha256": {name: digest(data) for name, data in files.items()},
            "guests_sha256": guests,
        }
        files["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
        files["SHA256SUMS"] = STACK["sums"](files)
        return files


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true", help="compare with the existing bundle")
    action.add_argument("--test", action="store_true", help="build and replay without publishing")
    args = parser.parse_args()
    a, b = (build(k) for k in STACK["KERNELS"])
    require(a == b, "independent radio builds differ")
    if not args.test:
        STACK["publish"](OUTPUT, a, args.check)
    print("PASS two identical builds and four ARM64 guests with isolated IPCR")
    print(a["SHA256SUMS"].decode(), end="")


if __name__ == "__main__":
    main()
