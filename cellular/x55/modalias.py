#!/usr/bin/env python3
"""Replay ARM64 kmod lookup against private module indexes. No loading or device access."""
from hashlib import sha256
from pathlib import Path
import runpy
import tempfile
import zlib


HERE = Path(__file__).resolve().parent
STACK = runpy.run_path(str(HERE / "build.py"))
BUILD, OUT = STACK["BUILD"], STACK["OUTPUT"]
require, pinned = STACK["require"], STACK["pinned"]
ARM = BUILD / "sysroot/usr"
BASE = ARM / "lib/modules/7.2.0"
TREE = "77e9f87d24fb752de264ca01fc5b45c89e8575bd2329e1b5788ab7918a2ff552"
KMOD = "14add84fa083fca75eb50d78c5fa50c7558a5d6bed16fff858df3d376c454221"
# The PCI IDs match the probe. Class codes and the nearby subsystem are test data.
RUN = r"""
root=/stage/lib/modules/7.2.0
mkdir -p "$root"
cp -a /arm/usr/lib/modules/7.2.0/{kernel,modules.order,modules.builtin,modules.builtin.modinfo} "$root/"
kmod=(qemu-aarch64 -L /arm)
index=("${kmod[@]}" /arm/usr/bin/depmod -b /stage -C /stage/empty.conf -a 7.2.0)
lookup=("${kmod[@]}" /arm/usr/bin/modprobe -S 7.2.0 --dry-run --ignore-install --show-depends)
target=pci:v000017CBd00000306sv000017CBsd0000010CbcFFsc00i00
other=pci:v000017CBd00000306sv000017CBsd0000010BbcFFsc00i00
wifi=pci:v000017CBd00001101sv000017CBsd00000000bc02sc80i00
early=("${lookup[@]}" -C /stage/config -d /stage/early)
"${early[@]}" panel_samsung_ams667xx01 >early-panel
if "${early[@]}" "$target" >early-target 2>early-error; then exit 2; fi
grep -Fq "Module $target not found in directory /stage/early/lib/modules/7.2.0" early-error
"${lookup[@]}" -C /stage/config -d /arm "$target" >shipped-target
for variant in stock both exact; do
    case "$variant" in
        stock) "${index[@]}" ;;
        both)
            mkdir "$root/updates"
            cp /stack/{alioth_x55_pci,alioth_sahara,mhi_net,rmnet}.ko "$root/updates/"
            "${index[@]}" ;;
        exact) cp alias.conf config/ ;;
    esac
    for query in target other wifi; do
        "${lookup[@]}" -d /stage -C /stage/config "${!query}" >"/stage/$variant-$query"
    done
done
"""


def early_index(stage):
    """Copy only the pinned boot archive's kmod indexes and effective module config."""
    root = HERE.parents[1]
    boot = runpy.run_path(str(root / "cellular/pcie/package.py"))["panel_base"]()
    parse = runpy.run_path(str(root / "scripts/build-alioth-early-adc.py"))["parse_member"]
    first, offset = parse(boot.ramdisk)
    second, _ = parse(zlib.decompress(boot.ramdisk[offset:].lstrip(b"\0"), 31))
    tree = first | second
    require(sha256(tree["usr/bin/kmod"][1]).hexdigest() == KMOD, "early kmod changed")
    modules = [Path(p).name for p in tree if ".ko" in p]
    require(len(modules) == 10 and not any("mhi" in p or "alioth_" in p for p in modules),
            "unexpected early modules")
    require(not any(key in (boot.header[64:576] + tree["config"][1]).replace(b"-", b"_")
                    for key in (b"mhi_pci_generic", b"alioth_x55_pci", b"alioth_sahara")),
            "unexpected early controller request")
    rules = "usr/lib/udev/rules.d/80-drivers.rules"
    require(tree[rules][1] == (BUILD / "sysroot" / rules).read_bytes() and
            b'ENV{MODALIAS}=="?*", RUN{builtin}+="kmod load"' in tree[rules][1], "changed driver rule")
    (stage / "config").mkdir()
    require(not list((BUILD / "sysroot/etc/modprobe.d").glob("*.conf")), "unexpected local kmod configuration")
    for path in sorted((ARM / "lib/modprobe.d").glob("*.conf")):
        contents = tree["usr/lib/modprobe.d/" + path.name][1]
        require(contents == path.read_bytes(), "different early and rootfs kmod settings")
        (stage / "config" / path.name).write_bytes(contents)
    modroot = "lib/modules/7.2.0"
    dest = stage / "early" / modroot
    dest.mkdir(parents=True)
    for key in ("alias.bin", "builtin.alias.bin", "builtin.bin", "dep.bin", "softdep", "symbols.bin"):
        name = "modules." + key
        (dest / name).write_bytes(tree[f"usr/{modroot}/{name}"][1])


def plan(path, root="/stage"):
    modules = []
    for line in path.read_text().splitlines():
        fields = line.split()
        require(len(fields) == 2 and fields[0] == "insmod"
                and fields[1].startswith(root + "/lib/modules/7.2.0/")
                and fields[1].endswith((".ko", ".ko.zst")), "unexpected dry-run operation")
        name = Path(fields[1]).name.removesuffix(".zst").removesuffix(".ko")
        if name not in modules:
            modules.append(name)
    return modules


def check(stage):
    generic = ["mhi", "mhi_pci_generic"]
    require(plan(stage / "early-panel", "/stage/early") == ["panel-samsung-ams667xx01"]
            and not (stage / "early-target").read_bytes(), "unexpected early selection")
    require(plan(stage / "shipped-target", "/arm") == generic, "unexpected shipped index")
    print("PASS early index resolves panel only, shipped rootfs resolves generic X55")
    require(plan(stage / "stock-target") == generic, "unexpected stock controller")
    require(plan(stage / "both-target") == [*generic, "alioth_x55_pci"], "unexpected alias conflict")
    require(plan(stage / "exact-target") == ["mhi", "alioth_x55_pci"], "ambiguous K40 lookup")
    baseline = plan(stage / "stock-wifi")
    require("mhi" in baseline and baseline[-1] == "ath11k_pci", "unexpected WLAN dependencies")
    for variant in ("stock", "both", "exact"):
        require(plan(stage / f"{variant}-other") == generic, "unrelated X55 affected")
        require(plan(stage / f"{variant}-wifi") == baseline, "WLAN lookup changed")
    print("PASS stock generic, both generic first, exact dedicated only")
    print("PASS different subsystem still generic, Wi-Fi dependency plan unchanged")


def main():
    pinned(BUILD / "host-root/usr/bin/qemu-aarch64", "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
    pinned(ARM / "bin/kmod", KMOD)
    require(all((ARM / "bin" / name).resolve(strict=True) == ARM / "bin/kmod"
                for name in ("depmod", "modprobe")), "unexpected kmod tools")
    inputs = [BASE / x for x in ("modules.order", "modules.builtin", "modules.builtin.modinfo")]
    inputs += [p for p in (BASE / "kernel").rglob("*") if p.is_file()]
    index = "".join(f"{sha256(p.read_bytes()).hexdigest()}  {p.relative_to(BASE)}\n" for p in sorted(inputs))
    require(sha256(index.encode()).hexdigest() == TREE, "stock module inputs changed")
    locks = runpy.run_path(str(HERE.parents[1] / "scripts/verify-alioth-candidates.py"))
    locks["verify"](HERE.parents[1], locks["parse"](locks["LOCK"].read_text())["x55-stack"])
    with tempfile.TemporaryDirectory(prefix="alioth-x55-kmod-", dir=BUILD) as tmp:
        stage = Path(tmp)
        early_index(stage)
        (stage / "empty.conf").touch()
        (stage / "alias.conf").write_text(f'alias {STACK["PCI_ALIAS"]} alioth_x55_pci\n')
        STACK["PANEL"]["sandbox"](stage, "--ro-bind", ARM, "/arm/usr", "--symlink", "usr/lib", "/arm/lib",
                                  "--ro-bind", OUT, "/stack", "--chdir", "/stage",
                                  "/usr/bin/bash", "-euc", RUN)
        check(stage)


if __name__ == "__main__":
    main()
