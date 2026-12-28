#!/usr/bin/env python3
"""Build and verify a local Android v0 boot image for the installed alioth port."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "images/alioth-linux-7.2.0-binderfs-test-boot.img"
SOURCE = ROOT / "build/alioth-binderfs-kernel"
DTC = ROOT / "build/alioth-binderfs-kernel-out/scripts/dtc/dtc"
DTS = Path("arch/arm64/boot/dts/qcom/sm8250-xiaomi-alioth.dts")
PATCH = ROOT / "kernel/patches/0001-alioth-pd-5v.patch"
OUTPUT = ROOT / "out/alioth-pd5v"
BASE_SHA = "012efe22b016a75ea5611f45e9b16eb23e25bc065975298d42ba8c0dcdb29c52"
DTB_SHA = "6a605c22e944fcfb335076240fc754b719da3b8b4f093b47514b2c1fe849564a"
RAMDISK_SHA = "b35f3bb9b1155bc9bba439f9b4a4cf8e2fa2e7dbda8b0c6185ddc3e2201bd3bd"
CONNECTOR = "/soc@0/spmi@c440000/pmic@2/typec@1500/connector"
PAGE = 4096
BOOT_BYTES = 0xc000000


def require(ok: bool, message: str) -> None:
    if not ok:
        raise ValueError(message)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def align(length: int, size: int = PAGE) -> int:
    return (length + size - 1) & -size


def properties(dtb: bytes) -> dict[str, dict[str, bytes]]:
    """Read structure tokens and property bytes, including phandles and symbols."""
    magic, total, start, strings, reserve, ver, compat, cpu, slen, length = struct.unpack_from(
        ">10I", dtb)
    require((magic, total, ver, compat, cpu) == (0xd00dfeed, len(dtb), 17, 16, 0),
            "unexpected FDT header")
    end = start + length
    require(40 <= reserve < start < end <= strings < strings + slen <= total,
            "invalid FDT offsets")
    require(dtb[reserve:start] == bytes(16), "unexpected memory reservation block")
    pos = start
    nodes = {}
    stack = []
    while pos + 4 <= end:
        kind, = struct.unpack_from(">I", dtb, pos)
        pos += 4
        if kind == 1:
            stop = dtb.index(b"\0", pos, end)
            stack.append(dtb[pos:stop].decode("ascii"))
            pos = align(stop + 1, 4)
            node = "/" + "/".join(stack[1:])
            require(node not in nodes, f"duplicate node {node}")
            nodes[node] = {}
        elif kind == 2:
            require(bool(stack), "unmatched FDT_END_NODE")
            stack.pop()
        elif kind == 3:
            require(bool(stack) and pos + 8 <= end, "property outside node")
            size, name_offset = struct.unpack_from(">II", dtb, pos)
            pos += 8
            require(name_offset < slen and pos + size <= end, "invalid property length")
            offset = strings + name_offset
            name = dtb[offset:dtb.index(b"\0", offset, strings + slen)].decode("ascii")
            props = nodes["/" + "/".join(stack[1:])]
            require(name not in props, f"duplicate property {name}")
            props[name] = dtb[pos:pos + size]
            pos = align(pos + size, 4)
        elif kind == 9:
            require(not stack and pos == end, "incomplete or trailing FDT structure")
            return nodes
        elif kind != 4:
            raise ValueError(f"invalid token {kind}")
    raise ValueError("missing FDT_END")


def check_dt(original: bytes, modified: bytes, *, active_ddr: bool = False) -> None:
    require(sha(original) == DTB_SHA, "unknown baseline DTB")
    expected = properties(original)
    port = expected[CONNECTOR]
    # The first fixed PDO is the original 5 V, 3 A entry, including DRP/data bits.
    require(port["sink-pdos"] == struct.pack(">II", 0x2601912c, 0x8b41915e)
            and port["op-sink-microwatt"] == struct.pack(">I", 33000000),
            "unexpected installed sink capabilities")
    port["sink-pdos"] = port["sink-pdos"][:4]
    port["op-sink-microwatt"] = struct.pack(">I", 10000000)
    if active_ddr:
        # #interconnect-cells = 2 on gem_noc and mc_virt. Keep the path,
        # both L3 endpoints and OPP tables identical to the installed image.
        for cpu in range(8):
            node = expected[f"/cpus/cpu@{cpu * 256:x}"]
            cells = list(struct.unpack(">10I", node["interconnects"]))
            require(cells == [6, 2, 0, 7, 1, 0, 8, 0, 8, 1], "unexpected CPU DDR path")
            cells[2] = cells[5] = 3  # QCOM_ICC_TAG_AMC | QCOM_ICC_TAG_WAKE
            node["interconnects"] = struct.pack(">10I", *cells)
    require(properties(modified) == expected, "unexpected DT change outside the selected profile")


def split_kernel(payload: bytes) -> tuple[bytes, bytes]:
    decoder = zlib.decompressobj(31)
    raw = decoder.decompress(payload) + decoder.flush()
    require(decoder.eof and raw[56:60] == b"ARM\x64" and b"Linux version 7.2.0 " in raw,
            "expected gzip-compressed arm64 Linux 7.2.0")
    return payload[:len(payload) - len(decoder.unused_data)], decoder.unused_data


def boot_id(kernel: bytes, ramdisk: bytes) -> bytes:
    # Android v0 header ID covers each section followed by its little-endian size.
    digest = hashlib.sha1(usedforsecurity=False)
    for part in (kernel, ramdisk, b""):
        digest.update(part)
        digest.update(struct.pack("<I", len(part)))
    return digest.digest() + bytes(12)


@dataclass(frozen=True)
class Boot:
    header: bytes
    kernel: bytes
    dtb: bytes
    ramdisk: bytes

    @classmethod
    def parse(cls, data: bytes) -> Boot:
        require(data[:8] == b"ANDROID!" and PAGE < len(data) <= BOOT_BYTES, "invalid image")
        size, _, rsize, _, second, _, _, page, version, _ = struct.unpack_from("<10I", data, 8)
        require((page, version, second) == (PAGE, 0, 0), "unsupported boot image layout")
        offset = page + align(size)
        require(rsize and offset + align(rsize) == len(data), "truncated or extra sections")
        require(not any(data[page + size:offset]) and not any(data[offset + rsize:]),
                "non-zero padding")
        payload = data[page:page + size]
        ramdisk = data[offset:offset + rsize]
        require(boot_id(payload, ramdisk) == data[576:608], "incorrect boot ID")
        kernel, dtb = split_kernel(payload)
        require(sha(ramdisk) == RAMDISK_SHA, "initramfs mismatch")
        return cls(data[:page], kernel, dtb, ramdisk)

    def pack(self, dtb: bytes, kernel: bytes | None = None, *, active_ddr: bool = False) -> bytes:
        check_dt(self.dtb, dtb, active_ddr=active_ddr)
        kernel = self.kernel if kernel is None else kernel
        payload = kernel + dtb
        header = bytearray(self.header)
        struct.pack_into("<I", header, 8, len(payload))
        header[576:608] = boot_id(payload, self.ramdisk)
        data = (bytes(header) + payload + bytes(-len(payload) % PAGE)
                + self.ramdisk + bytes(-len(self.ramdisk) % PAGE))
        require(Boot.parse(data) == Boot(bytes(header), kernel, dtb, self.ramdisk),
                "image failed readback")
        return data


def compile_dtb(source: Path, dtc: Path) -> tuple[bytes, int]:
    """Require an exact reproduction before building the two-property change."""
    def compile_one(dts: Path):
        pre = subprocess.run([
            "gcc", "-E", "-x", "assembler-with-cpp", "-nostdinc", "-undef", "-D__DTS__",
            "-I", source / "scripts/dtc/include-prefixes", "-I", (source / DTS).parent, dts,
        ], stdout=subprocess.PIPE, check=True)
        result = subprocess.run([dtc, "-@", "-I", "dts", "-O", "dtb"],
                                input=pre.stdout, capture_output=True)
        require(result.returncode == 0, result.stderr.decode(errors="replace"))
        warnings = [line.split(b"Warning (", 1)[1] for line in result.stderr.splitlines()
                    if b"Warning (" in line]
        return result.stdout, sorted(warnings)

    old, warnings = compile_one(source / DTS)
    require(sha(old) == DTB_SHA, "source or DTC does not reproduce installed DTB")
    with tempfile.TemporaryDirectory(prefix="alioth-pd-") as root:
        temp = Path(root) / DTS
        temp.parent.mkdir(parents=True)
        shutil.copyfile(source / DTS, temp)
        subprocess.run(["patch", "-p1", "--batch", "--forward", "--fuzz=0", "-i", PATCH],
                       cwd=root, check=True)
        new, new_warnings = compile_one(temp)
    require(warnings == new_warnings, "DTC warnings changed")
    check_dt(old, new)
    return new, len(warnings)


def build(source: Path, dtc: Path, base: Path, output: Path) -> dict:
    original = base.read_bytes()
    require(sha(original) == BASE_SHA, "requires the installed BinderFS image")
    baseline = Boot.parse(original)
    dtb, warnings = compile_dtb(source, dtc)
    image = baseline.pack(dtb)
    name = "alioth-7.2.0-binderfs-pd5v-test.img"
    manifest = {
        "status": "offline_verified_not_booted",
        "base_sha256": BASE_SHA,
        "image": name,
        "sha256": sha(image),
        "bytes": len(image),
        "dtb_sha256": sha(dtb),
        "base_dtb_sha256": DTB_SHA,
        "unchanged_kernel_gzip_sha256": sha(baseline.kernel),
        "unchanged_initramfs_sha256": sha(baseline.ramdisk),
        "patch_sha256": sha(PATCH.read_bytes()),
        "dtc": subprocess.check_output([dtc, "-v"], text=True).strip(),
        "inherited_dtc_warnings": warnings,
        "new_dtc_warnings": 0,
        "changed_properties": [f"{CONNECTOR}/{p}" for p in ("sink-pdos", "op-sink-microwatt")],
    }
    output.mkdir(parents=True, exist_ok=True)
    targets = {name: image, "alioth-pd5v.dtb": dtb,
               "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode()}
    targets["SHA256SUMS"] = "".join(f"{sha(v)}  {k}\n" for k, v in targets.items()).encode()
    for filename, data in targets.items():
        dest = output / filename
        require(not dest.is_symlink() and (not dest.exists() or dest.is_file()),
                f"unexpected output {dest}")
        with tempfile.NamedTemporaryFile(dir=output, delete=False) as tmp:
            tmp.write(data)
        Path(tmp.name).replace(dest)
        require(dest.read_bytes() == data, f"failed to write {dest}")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--dtc", type=Path, default=DTC)
    parser.add_argument("--base", type=Path, default=BASE)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    print(json.dumps(build(args.source, args.dtc, args.base, args.output), indent=2))
