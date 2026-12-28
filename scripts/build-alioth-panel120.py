#!/usr/bin/env python3
"""Build a detached power4 panel timing experiment. Never deploy or boot on hardware."""
import argparse
import gzip
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from alioth_boot import Boot, PAGE, ROOT, align, boot_id, require, sha

BUILD = ROOT / "build"
LAB = BUILD / "alioth-panel120"
BASE = ROOT / "out/alioth-kernel-power4/alioth-7.2.0-power4-test.img"
PATCH = ROOT / "kernel/optional/alioth-panel-120-perpetua.patch"
DRIVER = "drivers/gpu/drm/panel/panel-samsung-ams667xx01"
MEMBER = ("usr/lib/modules/7.2.0/kernel/" + DRIVER + ".ko.zst").encode()
ORIGINAL = "b0a0cded5397f5e6b485c014d21ccff726475bb9247010a123a1b3ea51c1c1f8"
OLD = (322391, 1080, 1096, 1104, 1112, 0, 2400, 2404, 2408, 2416, 0)
NEW = (414616, 1080, 1184, 1192, 1296, 0, 2400, 2500, 2508, 2666, 0)
GZIP_OFFSET = 399360


def pinned(path, expected):
    require(not path.is_symlink() and sha(path.read_bytes()) == expected, "changed input: " + str(path))
    return path


def sandbox(work, *args):
    subprocess.run(["unshare", "--user", "--map-root-user", "--net", "--", "bwrap",
                    "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--die-with-parent",
                    "--new-session", "--clearenv", "--dev", "/dev", "--proc", "/proc",
                    "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", "/etc",
                    "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/rust/bin:/usr/bin",
                    "--setenv", "LC_ALL", "C", "--ro-bind", BUILD / "host-root/usr", "/usr",
                    "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
                    "--symlink", "usr/bin", "/bin", "--bind", work, "/stage", *args],
                   stdin=subprocess.DEVNULL, timeout=180, check=True)


def module(work, label, patched):
    base = BUILD / ("alioth-kernel-power4-" + label)
    source = pinned(base / "src" / (DRIVER + ".c"),
                    "e539280aa688cb2ca0da7f22ce3d1992b32db12c41216659296933431d94026f")
    pinned(base / "obj/.config", "98c3cb0e3eb55650af7f01d74ef77e5a3c37af88841b66532f6cd85035143845")
    exports = pinned(base / "obj/vmlinux.symvers", "9c14182242b867f099b47f97090620d3d228bd15e9a67f4c35e4025c98857951")
    pinned(base / "obj/arch/arm64/boot/Image.gz", "71ec7ac911e7459a3e039ca17862b2afaa341d51a7f14bdf8b4b4bc781a0586c")
    work.mkdir()
    src = work / "panel.c"
    src.write_bytes(source.read_bytes())
    if patched:
        subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", src], input=PATCH.read_bytes(), check=True)
        # Compare exactly the first 120 Hz entry, retaining the entire 7.2 driver around it.
        upstream = pinned(BUILD / "alioth-perpetua/stock-a/src" / (DRIVER + ".c"),
                          "3cf4151364432b64ba3667f96d5b1763b30ca8fe2282ce0bf67d20aebde71a40")
        def preferred(path):
            return path.read_bytes().split(b"alioth_modes[] = {", 1)[1].split(b"\n\t},", 1)[0]
        require(src.read_bytes() == source.read_bytes().replace(preferred(source), preferred(upstream), 1),
                "the change must be limited to the upstream 120 Hz entry")
    # Same paths as the original Kbuild invocation inside a fresh namespace.
    # A private object tree prevents generated files from touching either reference build.
    subprocess.run(["cp", "-a", "--reflink=auto", base / "obj", work / "obj"], check=True)
    root = "/work/build/" + base.name
    sandbox(work, "--ro-bind", BUILD / "rustup/toolchains/1.98.0-x86_64-unknown-linux-gnu", "/rust",
            "--ro-bind", base / "src", root + "/src",
            "--ro-bind", src, root + "/src/" + DRIVER + ".c",
            "--bind", work / "obj", root + "/obj", "--chdir", root, "/usr/bin/bash", "-euc", """
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-
export TZ=UTC PYTHONHASHSEED=0 SOURCE_DATE_EPOCH=1787961600
export KBUILD_BUILD_TIMESTAMP="Sat Aug 29 00:00:00 UTC 2026"
export KBUILD_BUILD_USER=local KBUILD_BUILD_HOST=alioth-review KBUILD_BUILD_VERSION=1 LOCALVERSION=
export KCFLAGS="-fdebug-prefix-map=$PWD=/usr/src/alioth -fmacro-prefix-map=$PWD=/usr/src/alioth"
export KAFLAGS="-fdebug-prefix-map=$PWD=/usr/src/alioth"
make -C "$PWD/src" O="$PWD/obj" W=1 -j2 drivers/gpu/drm/panel/panel-samsung-ams667xx01.ko
aarch64-linux-gnu-nm -u obj/drivers/gpu/drm/panel/panel-samsung-ams667xx01.ko > /stage/imports
""")
    require((base / "obj/.config").read_bytes() == (work / "obj/.config").read_bytes(), "config drift")
    imports = {line.split()[-1] for line in (work / "imports").read_text().splitlines()}
    require(imports and imports <= {line.split()[1] for line in exports.read_text().splitlines()},
            "unresolved symbols")
    obj = work / "obj" / (DRIVER + ".ko")
    for key, value in (("intree", "Y"), ("vermagic", "7.2.0 SMP preempt mod_unload aarch64"),
                       ("name", "panel_samsung_ams667xx01")):
        require(subprocess.check_output(["modinfo", "-F", key, obj], text=True).strip() == value, key)
    return obj.read_bytes()


def elf_sections(data):
    require(data[:6] == b"\x7fELF\x02\x01" and data[18:20] == b"\xb7\x00", "not AArch64 ELF")
    offset, = struct.unpack_from("<Q", data, 40)
    size, count, names = struct.unpack_from("<HHH", data, 58)
    entries = [struct.unpack_from("<IIQQQQ", data, offset + size * i) for i in range(count)]
    table = entries[names][4]
    return {data[table + name:].split(b"\0", 1)[0].decode(): data[start:start + length]
            for name, kind, flags, _, start, length in entries if flags & 2 and kind == 1}


def compare(original, rebuilt, candidate):
    stock, old, new = map(elf_sections, (original, rebuilt, candidate))
    require(stock == old and ".text" in old, "rebuilt allocated contents differ from shipped panel")
    rodata = old[".rodata"]
    before, after = (struct.pack("<I10H", *mode) for mode in (OLD, NEW))
    require(rodata.count(before) == 1 and new == {**old, ".rodata": rodata.replace(before, after)},
            "unexpected loaded code or data change")


def replace_member(ramdisk, before, after):
    """Change one regular file in the pinned first newc. Keep the gzip stream at its exact offset."""
    require(ramdisk[GZIP_OFFSET:GZIP_OFFSET + 3] == b"\x1f\x8b\x08", "unexpected second archive")
    archive = bytearray()
    pos = replaced = 0
    while pos < GZIP_OFFSET:
        header = ramdisk[pos:pos + 110]
        require(header[:6] == b"070701", "wrong newc format")
        size, n = int(header[54:62], 16), int(header[94:102], 16)
        name = ramdisk[pos + 110:pos + 110 + n]
        start = align(pos + 110 + n, 4)
        end = align(start + size, 4)
        require(n and name.endswith(b"\0") and end <= GZIP_OFFSET, "malformed newc entry")
        if name == MEMBER + b"\0":
            require(ramdisk[start:start + size] == before, "wrong panel in ramdisk")
            archive.extend(header[:54] + f"{len(after):08x}".encode() + ramdisk[pos + 62:start])
            archive.extend(after + bytes(-len(after) % 4))
            replaced += 1
        else:
            archive.extend(ramdisk[pos:end])
        pos = end
        if name == b"TRAILER!!!\0":
            break
    require(replaced == 1 and name == b"TRAILER!!!\0" and not any(ramdisk[pos:GZIP_OFFSET]),
            "unexpected archive contents")
    require(len(archive) <= GZIP_OFFSET, "new module does not fit")
    return bytes(archive) + bytes(GZIP_OFFSET - len(archive)) + ramdisk[GZIP_OFFSET:]


def package(image, before, after):
    base = Boot.parse(image)
    offset = PAGE + align(len(base.kernel) + len(base.dtb))
    changed = replace_member(base.ramdisk, before, after)
    data = bytearray(image)
    data[offset:offset + len(changed)] = changed
    data[576:608] = boot_id(base.kernel + base.dtb, changed)
    output = bytes(data)
    require(output[:576] == image[:576] and output[608:offset] == image[608:offset], "boot payload changed")
    require(replace_member(changed, after, before) == base.ramdisk, "non-reversible archive edit")
    first, rest = changed[:GZIP_OFFSET], changed[GZIP_OFFSET:]
    actual = subprocess.check_output(["bsdtar", "-xOf", "-", MEMBER.decode()], input=first)
    require(actual == after, "module readback failed")
    second = subprocess.check_output(["bsdtar", "-tf", "-"], input=rest).splitlines()
    require(not any(b"ams667xx01" in path for path in second), "panel overwritten by second archive")
    return output, changed, actual


def probe_vm(work, kernel, before, after):
    """Exercise only module registration in an empty, networkless ARM64 guest."""
    qemu = pinned(BUILD / "alioth-camera-vm/root/usr/bin/qemu-system-aarch64",
                  "6f16cea44da813a65a1076886f63687350a0173e188873ba227dcc06f5c16b27")
    cpio = pinned(BUILD / "alioth-binderfs-kernel-out/usr/gen_init_cpio",
                  "a992bcb814df2b4c375e9629ba1d2393d51d53784b380a6ddc6da5b5a057c95c")
    # Reuse the existing PID 1 and its machine guard; keep radio tests out of this guest.
    init = (ROOT / "tests/fixtures/alioth-vm-init.c").read_text()
    a = init.index('    load("/qcom-vadc-common.ko.zst"')
    b = init.index('    dprintf(1, "PASS VM boot')
    calls = ''.join(f'    exercise("/{name}.ko.zst", "panel_samsung_ams667xx01");\n'
                    for name in ("stock", "candidate"))
    (work / "init.c").write_text(init[:a] + calls + init[b:])
    sandbox(work, "--chdir", "/stage", "/usr/bin/aarch64-linux-gnu-gcc",
            "-static", "-O2", "-Wall", "-Werror", "-Wno-unused-function", "init.c", "-o", "init")
    (work / "stock.ko.zst").write_bytes(before)
    (work / "candidate.ko.zst").write_bytes(after)
    spec = ["dir /dev 0755 0 0", "dir /proc 0555 0 0", "dir /sys 0555 0 0",
            "dir /alioth-test-guest 0555 0 0", "nod /dev/console 0600 0 0 c 5 1"]
    spec.extend(f"file /{name} {name} 0500 0 0" for name in ("init", "stock.ko.zst", "candidate.ko.zst"))
    (work / "guest.list").write_text("\n".join(spec) + "\n")
    payload = subprocess.check_output([cpio, "-t", "1787961600", "guest.list"], cwd=work)
    (work / "guest.cpio.gz").write_bytes(gzip.compress(payload, mtime=0))
    (work / "Image").write_bytes(gzip.decompress(kernel))
    result = subprocess.run([qemu, "-no-user-config", "-nodefaults", "-machine", "virt,gic-version=3",
                             "-accel", "tcg,thread=single", "-cpu", "cortex-a72", "-smp", "1", "-m", "512M",
                             "-display", "none", "-serial", "stdio", "-monitor", "none", "-no-reboot",
                             "-nic", "none", "-sandbox", "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
                             "-kernel", "Image", "-initrd", "guest.cpio.gz", "-append",
                             "console=ttyAMA0 panic=-1 loglevel=5 rdinit=/init alioth.testguest=1"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            cwd=work, text=True, timeout=35,
                            env={"PATH": "/usr/bin:/bin", "LD_LIBRARY_PATH": str(qemu.parent.parent / "lib"), "LC_ALL": "C"})
    print(result.stdout)
    require(not result.returncode and "PASS VM boot 7.2.0 aarch64" in result.stdout and
            all("PASS module /" + n + ".ko.zst panel_samsung_ams667xx01" in result.stdout for n in ("stock", "candidate"))
            and not re.search(r"FAIL VM|Kernel panic|WARNING: CPU:|BUG:|Oops:|KASAN:|Unknown symbol", result.stdout),
            "virtual module load/unload failed")
    return result.stdout.encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "out/alioth-panel120-power4")
    args = parser.parse_args()
    require(not os.path.lexists(args.output), "output already exists")
    image = pinned(BASE, "d5b756971f1689e978c990218ce7c0f705436a0855e17f5af9ca9ea752d096c6").read_bytes()
    pinned(PATCH, "8513d1a42af7f929ced9200c433d6f581cdbd13799e3ab64c4d9b1758781b122")
    stock = pinned(BUILD / "sysroot" / MEMBER.decode(), ORIGINAL).read_bytes()
    boot = Boot.parse(image)
    LAB.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=LAB) as temp:
        folder = Path(temp)
        old = module(folder / "old", "a", False)
        new = module(folder / "a", "a", True)
        require(new == module(folder / "b", "b", True), "independent modules differ")
        compare(subprocess.check_output(["zstd", "-dcq"], input=stock), old, new)
        encoded = subprocess.check_output(["zstd", "-19", "-q", "-c"], input=new)
        output, ramdisk, actual = package(image, stock, encoded)
        require(subprocess.check_output(["zstd", "-dcq"], input=actual) == new, "module changed")
        log = probe_vm(folder, boot.kernel, stock, actual)
        manifest = {"base_sha256": sha(image), "kernel_gzip_sha256": sha(boot.kernel), "dtb_sha256": sha(boot.dtb),
                    "initramfs_sha256": sha(ramdisk), "module_sha256": sha(new), "compressed_module_sha256": sha(actual),
                    "patch_sha256": sha(PATCH.read_bytes()), "image_sha256": sha(output),
                    "same_module_builds": 2, "virtual_module_check": True, "tested_on_phone": False}
        print(json.dumps(manifest, indent=2))
        stage = folder / "result"
        stage.mkdir()
        (stage / "alioth-7.2.0-power4-panel120-test.img").write_bytes(output)
        (stage / "panel-samsung-ams667xx01.ko.zst").write_bytes(actual)
        (stage / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
        (stage / "vm.log").write_bytes(log)
        (stage / "SHA256SUMS").write_text("".join(f"{sha(p.read_bytes())}  {p.name}\n" for p in sorted(stage.iterdir())))
        require(not os.path.lexists(args.output), "output appeared during build")
        stage.rename(args.output)


if __name__ == "__main__":
    main()
