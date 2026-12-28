#!/usr/bin/env python3
"""Check PCI enumeration and module policy on QEMU virt, with no storage or network."""
import gzip
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from alioth_boot import require

GUEST = runpy.run_path(str(ROOT / "scripts/test-alioth-kernel-vm.py"))
PANEL = runpy.run_path(str(ROOT / "scripts/build-alioth-panel120.py"))
pinned = PANEL["pinned"]
VM = GUEST["VM"]
DTC = ROOT / "build/alioth-kernel-power4-a/obj/scripts/dtc/dtc"
MODULES = ROOT / "build/sysroot/usr/lib/modules/7.2.0/kernel/drivers/bus/mhi/host"
GUARD = ROOT / "out/alioth-cellular-guard4-a/kernel/modules"


def initramfs(tmp):
    # Use the same VM guard, driver fixtures, load and unload checks as the daily kernel.
    source = pinned(ROOT / "tests/fixtures/alioth-vm-init.c",
                    "73eb762c4eaa715ef34de799cd32bd0b5d63e0196012b901520d2683f0809160").read_text()
    source = source.replace("int main(void)", '#include "test-slot.h"\nint main(void)')
    source = source.replace("    wireless();", "    test_slot();\n    wireless();")
    work = tmp / "compile"
    work.mkdir()
    (work / "init.c").write_text(source)
    (work / "test-slot.h").write_bytes((HERE / "test-slot.h").read_bytes())
    PANEL["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                     "-static", "-Wall", "-Wextra", "-Werror", "-O2", "init.c", "-o", "init")
    modules = {}
    firmware = GUEST["sysroot_modules"](modules)
    extra = {
        "mhi_pci_generic.ko.zst": pinned(MODULES / "mhi_pci_generic.ko.zst",
            "14116099b262de686db93ed8d42e38f43c78a46db82912e46f3a43e4f2e50908"),
        "candidate.ko": pinned(GUARD / "mhi_pci_generic.ko",
            "2b78cc811c3bc71929335fa08e6c901e212c01be3a848d7b5c496fdfc00179bd"),
        "alioth_sahara.ko": pinned(GUARD / "alioth_sahara.ko",
            "ffa090b6d27f7599f94d2648b94f37b4926915eae398b0c101b1824483220bd7"),
        "panel.ko.zst": pinned(ROOT / "out/alioth-panel120-power4/panel-samsung-ams667xx01.ko.zst",
            "6080c92447364e9ae813be0698910d53cc429cc4c5c8f7660c73c629c3b2da28"),
        "ft8756.ko": pinned(ROOT / "out/alioth-kernel-power4/modules/ft8756.ko",
            "18e53280f43cbffdb4d10046b3416f8597fc93380c1d7e60ca4c0830b1ea31f7"),
        "qcom_fg.ko": pinned(ROOT / "out/alioth-kernel-power4/modules/qcom_fg.ko",
            "75297b744b48532b05c20ec93a44f185e78b2d63fc5c70d6c8dcca2b6b136022"),
    }
    require(modules.keys().isdisjoint(extra), "unexpected duplicate module")
    modules.update({k: v.read_bytes() for k, v in extra.items()})
    pinned(ROOT / "build/alioth-binderfs-kernel-out/usr/gen_init_cpio",
           "a992bcb814df2b4c375e9629ba1d2393d51d53784b380a6ddc6da5b5a057c95c")
    GUEST["prepare"](tmp, modules, firmware, init=work / "init")
    return set(modules) - {"mhi_pci_generic.ko.zst", "candidate.ko", "alioth_sahara.ko"}


def check(kernel_gzip, extra_arguments):
    qemu = pinned(GUEST["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    pinned(DTC, "5006d34cdb44c5d06c5878e08d45edfbb52713c3bce69f2c6f1509ac6b5ce064")
    env = {"LD_LIBRARY_PATH": str(VM / "lib"), "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
    with tempfile.TemporaryDirectory(prefix="alioth-pcie-", dir="/tmp") as folder:
        tmp = Path(folder)
        expected = initramfs(tmp)
        (tmp / "Image").write_bytes(gzip.decompress(kernel_gzip))

        def launch(suffix, *options):
            args = [qemu, "-no-user-config", "-nodefaults", "-machine", "virt,gic-version=3" + suffix,
                    "-accel", "tcg,thread=single", "-cpu", "cortex-a72", "-smp", "1", "-m", "512M",
                    "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot", "-nic", "none",
                    "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
                    "-device", "pcie-root-port,id=rp,addr=1.0,chassis=1",
                    "-device", "qemu-xhci,bus=rp,addr=0.0", *options]
            run = subprocess.run(args, cwd=tmp, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, timeout=75, text=True, errors="replace")
            require(run.returncode == 0 and not GUEST["BAD"].search(run.stdout), run.stdout[-3500:])
            return run.stdout

        launch(",dumpdtb=virt.dtb")
        dts = subprocess.check_output([DTC, "-I", "dtb", "-O", "dts", tmp / "virt.dtb"], text=True)
        # This virtual xHCI function has a built-in matching PCI driver. Keep
        # the structure and device/function cells of the K40 downstream slot.
        results = []
        for hold, block in ((False, False), (True, False), (True, True)):
            blob = dts + """
&{/pcie@10000000} {
    linux,pci-domain = <2>;
    pcie@1 {
        reg = <0x800 0 0 0 0>;
        device_type = "pci";
        #address-cells = <3>;
        #size-cells = <2>;
        ranges;
        bus-range = <1 255>;
        aspm-no-l0s;
        wwan@0 {
            compatible = "pci1b36,d";
            reg = <0x10000 0 0 0 0>;
            status = "%s";
        };
    };
};
""" % ("disabled" if hold else "okay")
            subprocess.run([DTC, "-I", "dts", "-O", "dtb", "-o", tmp / "test.dtb"],
                           input=blob, check=True, text=True, stderr=subprocess.PIPE)
            cmdline = ("console=ttyAMA0 panic=-1 loglevel=5 rdinit=/init alioth.testguest=1 "
                       f"alioth.hold={int(hold)} alioth.block={int(block)}")
            if block:
                cmdline += " " + extra_arguments
            log = launch("", "-kernel", "Image", "-initrd", "initramfs.gz", "-dtb", "test.dtb",
                         "-append", cmdline)
            driver = "none" if hold else "xhci"
            policy = "blocked" if block else "loadable"
            require(GUEST["MARKER"] in log and f"PASS virtual PCI slot visible, driver={driver}" in log
                    and f"PASS {policy} stock, guard4 and Sahara" in log
                    and all("PASS module /" + item + " " in log for item in expected), log[-3500:])
            results.append({"driver": driver, "mhi_modules": policy, "daily_modules": len(expected)})
        return results
