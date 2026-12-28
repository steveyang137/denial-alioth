#!/usr/bin/env python3
"""Replay the Linux 7.2 firmware loader in disposable, diskless ARM64 guests."""
import argparse
import gzip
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
require, pinned = STACK["require"], STACK["pinned"]
SAHARA = HERE.parent / "kernel/alioth_sahara.c"
SAHARA_SHA = "01ceca4eb446999e8ee9234073e07cefb42a7909366413eac3c86b5163d2d2d4"
STARTUP_PATCH = HERE.parent / "start/sahara.patch"
STARTUP_SHA = "b11899cda3863e6602986d83a4388047344d4ef6329006226cd530b5a880d6d5"
PATCHED_SHA = "9f9eac5bd89bb46ce6dda06cf3ff4026306a08e4ae0a9000f2badc81b44ce18c"
PARAMETER = "firmware_class.path=/run/alioth-x55"
OEM = runpy.run_path(str(ROOT / "scripts/alioth_fat16.py"))["X55"]
NAMES = OEM | {"efs1.bin": 16, "efs2.bin": 17, "efs3.bin": 20, "mdmddr.mbn": 34}
CPIO = """dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /sys 0555 0 0
dir /proc 0555 0 0
dir /run 0755 0 0
dir /fw-guest-only 0555 0 0
file /init init 0500 0 0
file /fwguest.ko fwguest.ko 0400 0 0
"""


def sources(ext, startup=False):
    """Take next_packet verbatim from guard4 or the startup module's patched copy."""
    ext.mkdir()
    source = pinned(SAHARA, SAHARA_SHA)
    if startup:
        shutil.copyfile(source, ext / source.name)
        source = ext / source.name
        subprocess.run(["patch", "--batch", "--fuzz=0", "--forward", "--silent", "-p1"],
                       cwd=ext, input=pinned(STARTUP_PATCH, STARTUP_SHA).read_bytes(),
                       check=True, timeout=10)
        pinned(source, PATCHED_SHA)
    end = "static atomic_t boot_aborted" if startup else "static void sahara_work("
    protocol, marker, _ = source.read_text().partition(end)
    records = re.findall(r'\[(\d+)\]\s*= "qcom/sdx55m/([a-z0-9_.]+)"', protocol)
    require(marker and "static int next_packet(" in protocol and
            len(records) == len(NAMES) == 17 and
            {name: int(index) for index, name in records} == NAMES,
            "unexpected firmware table or Sahara source")
    (ext / "sahara.inc").write_text(protocol)
    (ext / "names.inc").write_text("".join(
        f'    {{ {index}, "{name}" }},\n' for name, index in sorted(NAMES.items())))
    flags = "ccflags-y += -DFWGUEST_STARTUP\n" if startup else ""
    (ext / "Kbuild").write_text("obj-m := fwguest.o\n" + flags)
    shutil.copyfile(HERE / "guest-module.c", ext / "fwguest.c")
    shutil.copyfile(HERE / "guest-init.c", ext / "init.c")


def compile_guest(work, kernel, startup=False):
    ext = work / "ext"
    sources(ext, startup)
    STACK["compile_modules"](work, kernel)
    module = ext / "fwguest.ko"
    info = STACK["modinfo"]
    imports = {row.split()[-1] for row in (ext / "fwguest.ko.imports").read_text().splitlines()}
    require(info(module, "name") == "fwguest" and not info(module, "depends") and
            not info(module, "alias") and not info(module, "firmware") and
            info(module, "vermagic") == "7.2.0 SMP preempt mod_unload aarch64" and
            {"request_firmware", "request_firmware_direct", "release_firmware"} <= imports and
            ("sysfs_emit" in imports) == startup and
            not any(name.startswith(("pci_", "mhi_")) for name in imports),
            "guest fixture must only exercise the host firmware loader and local state machine")
    flags = ["-DFWGUEST_STARTUP"] if startup else []
    STACK["PANEL"]["sandbox"](ext, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc", *flags,
                              "-static", "-std=gnu11", "-Wall", "-Wextra", "-Werror",
                              "-O2", "init.c", "-o", "init")
    (ext / "init.list").write_text(CPIO)
    tool = "usr/gen_init_cpio"
    raw = subprocess.check_output([pinned(kernel / "obj" / tool, STACK["PINS"][tool]),
                                   "-t", "1787961600", "init.list"], cwd=ext, timeout=10)
    return gzip.compress(raw, compresslevel=1, mtime=0)


def command(kernel, ramdisk, configured):
    image = STACK["IMAGE"]
    args = VM["qemu_command"](pinned(kernel / "obj" / image, STACK["PINS"][image]), ramdisk)
    require(args[-2] == "-append" and "firmware_class.path" not in args[-1], "changed VM defaults")
    if configured:
        args[-1] += " " + PARAMETER
    return args


def check_log(log, configured, startup=False):
    expected = ["PASS virt ARM64 Linux 7.2.0, tmpfs 0700 noswap"]
    if configured:
        expected += ["PASS empty firmware directory rejected",
                     "PASS short ID 38 filename present, canonical request rejected"]
    if startup:
        expected += ["PASS read-only tmpfs noswap nosuid nodev noexec rejects writes"]
    if configured:
        if startup:
            expected += ["PASS Kupfer override hides staged files, temporary path read back"]
        expected += ["PASS 0400 synthetic images, sbl1 loader and 17 direct requests",
                     "PASS Sahara command switch, 17 repeated reads and multi-chunk transfers"]
        if startup:
            expected += ["PASS startup 17 READ_DATA64, 16 PENDING, 1 COMPLETE and boot_status"]
    else:
        expected += ["PASS staged files invisible without firmware_class.path"]
    if startup:
        expected += ["PASS tmpfs writable again for cleanup"]
    if configured:
        expected += ["PASS all requests rejected after unlink and unmount"]
        if startup:
            expected += ["PASS original Kupfer parameter restored and read back"]
    if startup:
        expected += ["PASS startup missing ID 38 ends SBL exchange"]
    expected += ["PASS guest module unloaded and staging removed"]
    require([line for line in log.splitlines() if line.startswith("PASS ")] == expected
            and log.count("reboot: Power down") == 1 and log.index("reboot: Power down") > log.index(expected[-1])
            and not re.search(r"FAIL|BUG:|WARNING:|Oops:|Kernel panic|Unknown symbol|"
                              r"Call trace:|disagrees about version|KASAN:|unbalanced", log), log[-3000:])


def replay(kernel, startup=False):
    pinned(VM["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    with tempfile.TemporaryDirectory(dir=STACK["BUILD"], prefix="alioth-x55-fwguest-") as tmp:
        work = Path(tmp)
        ramdisk = work / "guest.gz"
        data = compile_guest(work, kernel, startup)
        ramdisk.write_bytes(data)
        for configured in (False, True):
            task = subprocess.run(command(kernel, ramdisk, configured), cwd=work, timeout=70,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, errors="replace",
                                  env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(VM["VM"] / "lib")})
            check_log(task.stdout, configured, startup)
            task.check_returncode()
            print(kernel.name, PARAMETER if configured else "no custom path", flush=True)
            for line in task.stdout.splitlines():
                if line.startswith("PASS "):
                    print(line, flush=True)
        return STACK["digest"](data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--startup", action="store_true",
                        help="exercise the startup patch and READ_DATA64 in place of guard4")
    args = parser.parse_args()
    first, second = (replay(kernel, args.startup) for kernel in STACK["KERNELS"])
    require(first == second, "guest builds differ")
    print("PASS four diskless guests, two matching synthetic builds", first)


if __name__ == "__main__":
    main()
