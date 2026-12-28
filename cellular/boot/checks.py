"""Exercise the candidate's early module policy and standard firmware lookup in isolation."""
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

PCIE = runpy.run_path(str(HERE.parent / "pcie/vm.py"))
GUEST, PANEL = PCIE["GUEST"], PCIE["PANEL"]
pinned = PCIE["pinned"]
BUILD = ROOT / "build"
ARM = BUILD / "sysroot/usr"
LOOKUP = """
mkdir normal early-mask late
export SYSTEMD_IN_INITRD=0
export SYSTEMD_PROC_CMDLINE="$(cat /stage/line)"
runner=(qemu-aarch64 -L /arm)
"${runner[@]}" /arm/usr/lib/systemd/system-generators/systemd-debug-generator \
    /stage/normal /stage/early-mask /stage/late
lookup=("${runner[@]}" /arm/usr/bin/modprobe -S 7.2.0 --use-blacklist --dry-run \
        --ignore-install --show-depends -C /stage/config)
target=pci:v000017CBd00000306sv000017CBsd0000010CbcFFsc00i00
wifi=pci:v000017CBd00001101sv000017CBsd00000000bc02sc80i00
"${lookup[@]}" -d /stage/early panel_samsung_ams667xx01 > panel
if "${lookup[@]}" -d /stage/early "$target" > early-target 2> error; then exit 2; fi
grep -Fq "Module $target not found in directory /stage/early/lib/modules/7.2.0" error
"${lookup[@]}" -d /arm "$target" > modem
"${lookup[@]}" -d /arm "$wifi" > wlan
"""


def userspace(daily_line, trial_line, masks):
    """Check the phone distribution's ARM64 generator and kmod with private /proc/cmdline."""
    alias = runpy.run_path(str(HERE.parent / "x55/modalias.py"))
    pinned(BUILD / "host-root/usr/bin/qemu-aarch64",
           "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
    pinned(ARM / "bin/kmod", alias["KMOD"])
    require((ARM / "bin/modprobe").resolve(strict=True) == ARM / "bin/kmod", "unexpected modprobe")
    for name, expected in (
            ("lib/systemd/system-generators/systemd-debug-generator",
             "c3b884db7348f74396edc7e6b138ed382d76c093740daf7a6cc9690e128cd2c4"),
            ("lib/systemd/libsystemd-shared-261.2-1.so",
             "947f9d29e9c268ba6ead625fe0800460b33fda5e6421ab2eb6ddee4b2172efdb"),
            ("lib/modules/7.2.0/modules.alias.bin",
             "958eb17ee362d3bff7a9280bd662fd3f886134c5c18f392bea6cf599c2d2d795"),
            ("lib/modules/7.2.0/modules.dep.bin",
             "a09e010d9c5538366ea7b45948154a3cc7843defdb3965a1cc008f4a95efeb72")):
        pinned(ARM / name, expected)
    require(("Alias=" + masks[1]) in (ARM / "lib/systemd/system" / masks[0]).read_text().splitlines()
            and ("SystemdService=" + masks[1]) in
            (ARM / "share/dbus-1/system-services/org.freedesktop.ModemManager1.service").read_text().splitlines(),
            "ModemManager activation names changed")
    wlan = None
    for trial, line in ((False, daily_line), (True, trial_line)):
        with tempfile.TemporaryDirectory(prefix="alioth-x55-kmod-", dir=BUILD) as tmp:
            stage = Path(tmp)
            alias["early_index"](stage)
            (stage / "line").write_text(line + "\n")
            PANEL["sandbox"](stage, "--ro-bind", ARM, "/arm/usr", "--symlink", "usr/lib", "/arm/lib",
                             "--ro-bind", stage / "line", "/proc/cmdline", "--chdir", "/stage",
                             "/usr/bin/bash", "-euc", LOOKUP)
            masked = {p.name: p.readlink().as_posix() for p in (stage / "early-mask").iterdir()}
            require(masked == ({name: "/dev/null" for name in masks} if trial else {})
                    and not any((stage / "normal").iterdir()) and not any((stage / "late").iterdir()),
                    "unexpected systemd generator policy")
            require(alias["plan"](stage / "panel", "/stage/early") == ["panel-samsung-ams667xx01"]
                    and not (stage / "early-target").read_bytes(), "modem resolvable in initramfs")
            modem = alias["plan"](stage / "modem", "/arm")
            require(modem == ([] if trial else ["mhi", "mhi_pci_generic"]), "wrong X55 module plan")
            found = alias["plan"](stage / "wlan", "/arm")
            require("mhi" in found and found[-1] == "ath11k_pci" and wlan in (None, found),
                    "WLAN module plan changed")
            wlan = found
    return {"masked": list(masks), "x55_early": [], "x55_rootfs": modem, "wlan": wlan}


def initramfs(tmp):
    source = pinned(ROOT / "tests/fixtures/alioth-vm-init.c",
                    "73eb762c4eaa715ef34de799cd32bd0b5d63e0196012b901520d2683f0809160").read_text()
    source = source.replace("int main(void)", '#include "test-policy.h"\nint main(void)')
    source = source.replace("    wireless();", "    int fd = begin_policy();\n    wireless();\n    finish_policy(fd);")
    work = tmp / "compile"
    work.mkdir()
    (work / "init.c").write_text(source)
    for path in (HERE / "test-policy.h", HERE.parent / "pcie/test-slot.h"):
        (work / path.name).write_bytes(path.read_bytes())
    PANEL["sandbox"](work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
                     "-static", "-Wall", "-Wextra", "-Werror", "-O2", "init.c", "-o", "init")
    modules = {}
    firmware = GUEST["sysroot_modules"](modules)
    # These are input controls for the isolated guest only. No module is added to the phone image.
    for name, path, expected in (
            ("mhi_pci_generic.ko.zst", PCIE["MODULES"] / "mhi_pci_generic.ko.zst",
             "14116099b262de686db93ed8d42e38f43c78a46db82912e46f3a43e4f2e50908"),
            ("candidate.ko", PCIE["GUARD"] / "mhi_pci_generic.ko",
             "2b78cc811c3bc71929335fa08e6c901e212c01be3a848d7b5c496fdfc00179bd"),
            ("alioth_sahara.ko", PCIE["GUARD"] / "alioth_sahara.ko",
             "ffa090b6d27f7599f94d2648b94f37b4926915eae398b0c101b1824483220bd7"),
            ("panel.ko.zst", ROOT / "out/alioth-panel120-power4/panel-samsung-ams667xx01.ko.zst",
             "6080c92447364e9ae813be0698910d53cc429cc4c5c8f7660c73c629c3b2da28"),
            ("ft8756.ko", ROOT / "out/alioth-kernel-power4/modules/ft8756.ko",
             "18e53280f43cbffdb4d10046b3416f8597fc93380c1d7e60ca4c0830b1ea31f7"),
            ("qcom_fg.ko", ROOT / "out/alioth-kernel-power4/modules/qcom_fg.ko",
             "75297b744b48532b05c20ec93a44f185e78b2d63fc5c70d6c8dcca2b6b136022")):
        require(name not in modules, "duplicate VM module")
        modules[name] = pinned(path, expected).read_bytes()
    pinned(BUILD / "alioth-binderfs-kernel-out/usr/gen_init_cpio",
           "a992bcb814df2b4c375e9629ba1d2393d51d53784b380a6ddc6da5b5a057c95c")
    GUEST["prepare"](tmp, modules, firmware, init=work / "init")
    return set(modules) - {"mhi_pci_generic.ko.zst", "candidate.ko", "alioth_sahara.ko"}


def check_log(log, trial, expected):
    required = ["PASS virtual PCI slot visible, driver=xhci", GUEST["MARKER"], "reboot: Power down",
                "PASS module /alioth_sahara.ko alioth_sahara"]
    generic = ("mhi_pci_generic.ko.zst", "candidate.ko")
    if trial:
        required.extend(("PASS stock and guard4 blocked, Sahara loadable",
                         "PASS cfg80211 opened database and signature under /lib/firmware",
                         "PASS cfg80211 opened database and signature under /run/alioth-x55"))
        require(all("PASS module /" + name not in log for name in generic), "generic module enabled")
    else:
        required.append("PASS loadable stock, guard4 and Sahara")
        required.extend("PASS module /" + name + " " for name in generic)
        require("PASS cfg80211 opened" not in log, "trial firmware path on control")
    require(not GUEST["BAD"].search(log) and all(log.count(item) == 1 for item in required)
            and all("PASS module /" + name + " " in log for name in expected)
            and log.index("reboot: Power down") > log.index(GUEST["MARKER"]), log[-3500:])


def guests(kernel_gzip, arguments):
    """Exercise an enabled virtual PCI slot, both with and without the candidate policy."""
    vm = runpy.run_path(str(ROOT / "scripts/test-alioth-camera-gst.py"))
    pinned(vm["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    dtc = pinned(PCIE["DTC"], "5006d34cdb44c5d06c5878e08d45edfbb52713c3bce69f2c6f1509ac6b5ce064")
    with tempfile.TemporaryDirectory(prefix="alioth-x55-guest-", dir="/tmp") as folder:
        tmp = Path(folder)
        expected = initramfs(tmp)
        (tmp / "Image").write_bytes(gzip.decompress(kernel_gzip))
        command = vm["qemu_command"]("Image", "initramfs.gz")
        cmdline = command.pop()
        require(command.pop() == "-append" and command[command.index("-nic") + 1] == "none"
                and {"-drive", "-device", "-netdev", "-blockdev"}.isdisjoint(command), "not a diskless VM")
        command += ["-device", "pcie-root-port,id=rp,addr=1.0,chassis=1",
                    "-device", "qemu-xhci,bus=rp,addr=0.0"]

        def launch(*args):
            result = subprocess.run(command + list(args), stdin=subprocess.DEVNULL, cwd=tmp, timeout=70,
                                    text=True, errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(vm["VM"] / "lib")})
            require(result.returncode == 0, result.stdout[-3500:])
            return result.stdout

        launch("-machine", "dumpdtb=virt.dtb")
        dts = subprocess.check_output([dtc, "-I", "dtb", "-O", "dts", tmp / "virt.dtb"], text=True)
        results = []
        for trial in (False, True):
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
        alioth_sdx55m: wwan@0 {
            compatible = "pci1b36,d";
            reg = <0x10000 0 0 0 0>;
            status = "okay";
        };
    };
};
"""
            line = cmdline + " alioth.testguest=1"
            if trial:
                blob += (HERE / "trial.dtsi").read_text()
                line += " alioth.trial=1 " + arguments
            subprocess.run([dtc, "-I", "dts", "-O", "dtb", "-o", tmp / "test.dtb"],
                           input=blob, check=True, text=True, stderr=subprocess.PIPE)
            log = launch("-dtb", "test.dtb", "-append", line)
            check_log(log, trial, expected)
            results.append({"trial": trial, "driver": "xhci", "generic_blocked": trial,
                            "sahara_loadable": True, "daily_modules": len(expected),
                            "custom_firmware_path_observed": trial})
        return results
