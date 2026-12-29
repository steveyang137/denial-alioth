#!/usr/bin/env python3
"""Build an isolated boot-lifetime board driver and the no-SIM live control stack."""
import hashlib
import json
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
BOARD = HERE / "board"
ROOT = HERE.parents[1]
BUILD = ROOT / "build"
IPCR = runpy.run_path(str(HERE / "ipcr/build.py"))
STACK, require = IPCR["STACK"], IPCR["require"]
PANEL, pinned = STACK["PANEL"], STACK["pinned"]
KERNELS = tuple(BUILD / ("alioth-kernel-power4-" + label) for label in ("a", "b"))
OUT = ROOT / "out/alioth-x55-live-v1"
DTB = "arch/arm64/boot/dts/qcom/sm8250-xiaomi-alioth.dtb"
PINS = {
    **STACK["PINS"],
    STACK["IMAGE"]: "01f3c1fb1329f4fbdf56bdf3d0667dcf8c607f3ead7e0796c18a99cc45c8eaae",
    DTB: "77abf8ea0051d347861ead57d574a81968f44ca2516e1ec2f3276770f5a808d3",
}
MODULES = ("alioth_x55_board", "alioth_x55_pci", "alioth_sahara", "alioth_ipcr")


def daily_controller(old):
    require(hashlib.sha256(old.encode()).hexdigest() ==
            "2dae73e3575d96bd4b155e956ea90551454d017f0bacfef19af10a4a149f7290",
            "unexpected controller")
    text = old[:old.index("static bool trial_tree(")] + (
        "extern bool alioth_x55_ready(struct pci_dev *p);\n"
        "extern bool alioth_x55_irqs_ready(struct pci_dev *p, int count);\n\n"
    ) + old[old.index("static void trial_status"):]
    text = text.replace("!trial_tree()", "!alioth_x55_ready(pdev)")
    text = text.replace("\tmhi = devm_kzalloc", """	ret = pci_disable_link_state(pdev, PCIE_LINK_STATE_L0S);
	if (ret)
		return ret;
	mhi = devm_kzalloc""")
    text = text.replace("static void trial_remove(", '#include "pm.h"\n\nstatic void trial_remove(')
    text = text.replace("mhi_power_down(mhi, true);\n\tpci_clear_master(pdev);",
                        "x55_power_down(pdev, mhi);")
    text = text.replace("\tpci_set_power_state(pdev, PCI_D3hot);",
                        "\tif (pci_device_is_present(pdev))\n\t\tpci_set_power_state(pdev, PCI_D3hot);")
    text = text.replace("\tatomic_set(&stage, REGISTER);", """	if (!alioth_x55_irqs_ready(pdev, mhi->nr_irqs)) {
		ret = -ENODEV;
		goto clear_master;
	}
	atomic_set(&stage, REGISTER);""")
    text = text.replace(".shutdown = trial_shutdown,", ".shutdown = trial_shutdown,\n\t.driver.pm = &x55_pm,")
    text = text.replace("Single X55M boot trial", "Single live X55M startup")
    require(text.count("!alioth_x55_ready(pdev)") == 1 and "trial_tree" not in text and
            text.count("pci_disable_link_state(") == text.count(".driver.pm = &x55_pm") ==
            text.count("x55_power_down(pdev, mhi);") == text.count("if (pci_device_is_present(pdev))") ==
            text.count("!alioth_x55_irqs_ready(") == 1,
            "daily controller checks missing")
    return text


def plan(work, kernel, *, guest=True):
    base = IPCR["plan"](work, kernel)
    ext = work / "ext"
    for name in ("board.c", "mbi.h", "pm.h"):
        shutil.copyfile(BOARD / name, ext / name)
    ctrl = ext / "controller.c"
    ctrl.write_text(daily_controller(ctrl.read_text()))
    kbuild = (ext / "Kbuild").read_text().replace(" test_match.o", " alioth_x55_board.o")
    kbuild += "alioth_x55_board-y := board.o\n"
    if guest:
        fixture = work / "mock"
        fixture.mkdir()
        for name in ("board.c", "mbi.h", "guest.c"):
            shutil.copyfile(BOARD / name, fixture / name)
        (fixture / "Kbuild").write_text("obj-m := guest.o\n")
    (ext / "Kbuild").write_text(kbuild)
    return {name: hashlib.sha256((ext / name).read_bytes()).hexdigest()
            for name in sorted(set(base) | {"board.c", "mbi.h", "pm.h"})}


def compile_modules(work, kernel):
    require(kernel in KERNELS, "daily kernel required")
    obj = kernel / "obj"
    for name, expected in PINS.items():
        pinned(obj / name, expected)
    pinned(BUILD / "host-root/usr/bin/aarch64-linux-gnu-gcc",
           "fcf6be0b21e6d6d9271c52d0a348954c006c5858b8e6e595a3c133c841a84edf")
    target = "/work/build/" + kernel.name
    subprocess.run(["cp", "-a", "--reflink=auto", obj, work / "obj"], check=True)
    script = (STACK["HERE"] / "compile.sh").read_text().replace(
        "alioth-kernel-x55-v1-", "alioth-kernel-power4-")
    if (work / "mock").is_dir():
        script += 'make -s -C "$PWD/obj" M=/stage/mock -j2 W=1 KCFLAGS="$KCFLAGS -Werror" modules\n'
    (work / "compile.sh").write_text(script)
    PANEL["sandbox"](work, "--ro-bind", BUILD / "rustup/toolchains/1.98.0-x86_64-unknown-linux-gnu", "/rust",
                     "--ro-bind", kernel / "src", target + "/src",
                     "--bind", work / "obj", target + "/obj", "--chdir", target,
                     "/usr/bin/bash", "/stage/compile.sh")
    for name in (".config", "vmlinux.symvers", STACK["IMAGE"], DTB):
        pinned(work / "obj" / name, PINS[name])


def verify_log(log, mode, bad):
    # Require each milestone once, in order, including the negative cases.
    # Neither a loaded module nor an allocated IRQ proves delivery.
    markers = ["PASS refuses wrong board or missing opt-in"]
    if mode in ("ok", "msi"):
        kind = "msix" if mode == "ok" else "msi"
        markers += ["PASS guest same-ID generic unbound before dedicated probe",
                    "PASS allocated four translated guest MSI vectors, mode=" + kind,
                    f"PASS guest GIC routed four IRQs, mode={kind}, source=pending",
                    "PASS guest MSI released", "PASS guest same-ID generic unbound after dedicated removal",
                    "PASS boot-time binding and IRQ teardown",
                    "PASS phone stack refused virtual PCI"]
    else:
        require(mode in ("voltage", "mismatch"), "unknown guest mode")
        markers.append("PASS wrong supply rejected" if mode == "voltage" else "PASS foreign endpoint unbound")
    markers += ["PASS live guest complete", "reboot: Power down"]
    emitted = re.findall(r"(?:PASS |reboot: Power down)[^\n]*", log)
    require(emitted == markers and not bad.search(log) and
            not any(reason in log for reason in ("WARNING:", "Call trace:", "unbalanced", "IOMMU fault")),
            log[-4000:])


def exercise(work, kernel, modes=("ok", "msi", "voltage", "mismatch")):
    vm = runpy.run_path(str(HERE.parent / "pcie/vm.py"))
    guest = vm["GUEST"]
    init = work / "fixture"
    init.mkdir(exist_ok=True)
    shutil.copyfile(BOARD / "init.c", init / "init.c")
    PANEL["sandbox"](init, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc", "-static",
                     "-Wall", "-Wextra", "-Werror", "-O2", "init.c", "-o", "init")
    modules = {name + ".ko": (work / "ext" / (name + ".ko")).read_bytes()
               for name in MODULES}
    modules["guest.ko"] = (work / "mock/guest.ko").read_bytes()
    modules["mhi.ko.zst"] = STACK["dependencies"](work / "obj", True)["mhi.ko.zst"]
    qemu = pinned(guest["QEMU"], "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    dtc = pinned(vm["DTC"], "5006d34cdb44c5d06c5878e08d45edfbb52713c3bce69f2c6f1509ac6b5ce064")
    pinned(BUILD / "alioth-binderfs-kernel-out/usr/gen_init_cpio", PINS["usr/gen_init_cpio"])
    env = {"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(vm["VM"] / "lib"), "LC_ALL": "C"}
    results = {}
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="alioth-live-vm-") as folder:
        tmp = Path(folder)
        guest["prepare"](tmp, modules, {}, init=init / "init")
        image = pinned(kernel / "obj" / STACK["IMAGE"], PINS[STACK["IMAGE"]])

        def launch(suffix, device, *options):
            args = [qemu, "-no-user-config", "-nodefaults", "-machine",
                    "virt,gic-version=3,its=off,iommu=smmuv3" + suffix,
                    "-accel", "tcg,thread=single", "-cpu", "cortex-a72", "-smp", "1", "-m", "512M",
                    "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot", "-nic", "none",
                    "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
                    "-device", "pcie-root-port,id=rp,addr=1.0,chassis=1",
                    "-device", device + ",bus=rp,addr=0.0", *options]
            task = subprocess.run(args, cwd=tmp, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, timeout=70, text=True, errors="replace")
            require(task.returncode == 0, task.stdout[-3000:])
            return task.stdout

        launch(",dumpdtb=virt.dtb", "qemu-xhci")
        dts = subprocess.check_output([dtc, "-I", "dtb", "-O", "dts", tmp / "virt.dtb"], text=True)
        for mode in modes:
            extra = (BOARD / "guest.dts").read_text()
            if mode == "voltage":
                extra = extra.replace("880000", "850000")
            subprocess.run([dtc, "-q", "-I", "dts", "-O", "dtb", "-o", tmp / "guest.dtb"],
                           input=dts + extra, check=True, text=True)
            device = {"mismatch": "virtio-rng-pci", "msi": "qemu-xhci,msix=off,msi=on"}.get(mode, "qemu-xhci")
            log = launch("", device,
                         "-kernel", image, "-initrd", "initramfs.gz", "-dtb", "guest.dtb", "-append",
                         "console=ttyAMA0 panic=-1 loglevel=7 rdinit=/init -- " + mode)
            (work / (mode + ".log")).write_text(log)
            verify_log(log, mode, guest["BAD"])
            print("PASS diskless guest", mode, flush=True)
            results[mode] = True
    return results


def verify(work):
    ext = work / "ext"
    info = STACK["modinfo"]
    exports = {r.split()[1] for r in (work / "obj/Module.symvers").read_text().splitlines()}
    extra = {"alioth_sahara_abort", "alioth_x55_ready", "alioth_x55_irqs_ready"}
    require({r.split()[1] for r in (ext / "Module.symvers").read_text().splitlines()} == extra,
            "unexpected inter-module exports")
    require({p.stem for p in ext.glob("*.ko")} == set(MODULES), "unexpected module")
    files = {}
    for name in MODULES:
        path = ext / (name + ".ko")
        data = path.read_bytes()
        sections = PANEL["elf_sections"](data)
        labels = {s for k, v in sections.items() if k.startswith(".rodata") for s in v.split(b"\0")}
        imports = {r.split()[-1] for r in Path(str(path) + ".imports").read_text().splitlines()}
        pci = name == "alioth_x55_pci"
        deps = {"mhi", "alioth_sahara", "alioth_x55_board"} if pci else (
            set() if name == "alioth_x55_board" else {"mhi"})
        require(imports and imports - exports == (extra if pci else set()) and ".text" in sections
                and info(path, "name") == name and set(filter(None, info(path, "depends").split(","))) == deps
                and info(path, "vermagic") == "7.2.0 SMP preempt mod_unload aarch64",
                "module ABI mismatch: " + name)
        require(labels.isdisjoint({b"IPCR", b"IP_HW0", b"DIAG", b"mhi-pci-generic", b"linux,dummy-virt"}) and
                not any(s.startswith(("qrtr_", "rmnet_", "register_netdev", "pci_try_reset_function",
                                      "mhi_sync_power_up", "blkdev_", "kernel_write")) for s in imports),
                "unexpected control profile")
        if pci:
            require(info(path, "alias") == STACK["PCI_ALIAS"] and info(path, "parmtype") == "alioth_sdx55m:bool"
                    and {"mhi_get_exec_env", "mhi_async_power_up", "mhi_power_down", "mhi_pm_suspend",
                         "mhi_pm_resume", "pci_disable_link_state", "pci_save_state",
                         "pci_device_is_present", "pcim_enable_device"} <= imports
                    and imports.isdisjoint({"pci_disable_device", "pci_enable_device", "pcim_pin_device"})
                    and {b"qcom,flashless", b"aspm-no-l0s", b"alioth-x55-pci", b"qcom/sdx55m/sbl1.mbn",
                         b"boot_status", b"SAHARA", b"SAHARA_EFS", b"X55_IPCR"} <= labels, "invalid PCI profile")
        elif name == "alioth_x55_board":
            require(not info(path, "alias") and {"msi_create_parent_irq_domain", "of_changeset_apply",
                    "__device_set_driver_override", "dma_map_resource", "dma_unmap_resource",
                    "iommu_iova_to_phys", "irq_domain_alloc_irqs_parent", "irq_domain_free_irqs_parent"} <= imports
                    and {b"xiaomi,alioth", b"denial,x55-live", b"qcom,sm8250", b"pci17cb,0306"} <= labels,
                    "invalid board profile")
        else:
            expected = {"alioth_sahara": "6875ad9130f5aca1ba2e0427ecf26f647e85364e5304e4da5822f198013ecef2",
                        "alioth_ipcr": "38e5024069b89e4a8d3e67ac71998100f25f4e3e001eff7aa95e6bc23ead67da"}
            require(hashlib.sha256(data).hexdigest() == expected[name], "changed MHI client")
        files[path.name] = data
    return files


def build(kernel):
    print("Building against " + kernel.name, flush=True)
    with tempfile.TemporaryDirectory(dir=BUILD, prefix="alioth-live-pair-") as tmp:
        work = Path(tmp)
        sources = plan(work, kernel)
        compile_modules(work, kernel)
        files = verify(work)
        guests = exercise(work, kernel)
        manifest = {
            "kernel": "7.2.0 power4", "pins": PINS, "sources": sources, "guests": guests,
            "control": IPCR["CONTROL"], "flow_control": IPCR["POWER"]["FLOW"]["FLOW"],
            "modules": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        }
        files["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
        files["SHA256SUMS"] = STACK["sums"](files)
        return files


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = cli.parse_args()
    a, b = (build(k) for k in KERNELS)
    require(a == b, "independent daily module builds differ")
    if not args.test:
        STACK["publish"](OUT, a, args.check)
    print("PASS two identical power4 builds and eight isolated VM boots")
    print(a["SHA256SUMS"].decode(), end="")
