"""FAT16 reader and X55M allowlist for the source snapshot."""
import struct


def require(ok):
    if not ok:
        raise ValueError("unexpected factory metadata")


def names(raw):
    """Decode FAT16 entries, including the two long multi_image*.mbn names."""
    parts = []
    checksum = None
    seen = set()
    for pos in range(0, len(raw), 32):
        item = raw[pos:pos + 32]
        if not item[0]:
            break
        if item[0] == 0xe5:
            parts.clear()
            continue
        if item[11] == 0x0f:
            index = item[0] & 0x1f
            require(0 < index <= 20 and item[0] & 0xa0 == 0 and not item[12] and not any(item[26:28]))
            if item[0] & 0x40:
                require(not parts)
                checksum = item[13]
                parts = [None] * index
            require(parts and index == parts.count(None) and item[13] == checksum)
            parts[index - 1] = item[1:11] + item[14:26] + item[28:32]
            continue
        if parts:
            value = 0
            for byte in item[:11]:
                value = (((value & 1) << 7) + (value >> 1) + byte) & 255
            require(None not in parts and value == checksum)
            name, _, padding = b"".join(parts).decode("utf-16-le").partition("\0")
            require(not padding.strip("\uffff"))
            parts.clear()
        else:
            name, ext = item[:8].decode("ascii").rstrip(), item[8:11].decode("ascii").rstrip()
            if ext:
                name += "." + ext
        if item[11] & 8 or name in (".", ".."):
            continue
        require(name and "/" not in name and "\\" not in name and name.lower() not in seen)
        seen.add(name.lower())
        yield name.lower(), bool(item[11] & 16), *struct.unpack_from("<HI", item, 26)
    require(not parts)


class Fat16:
    """Checked firmware geometry. A short image may omit only unallocated tail clusters."""

    def __init__(self, source, length):
        self.source = source
        sector = self.read(0, 512)
        bps, spc, reserve, copies, entries, small, media, sectors = struct.unpack_from("<HBHBHHBH", sector, 11)
        total = small or struct.unpack_from("<I", sector, 32)[0]
        require(sector[54:62] == b"FAT16   " and sector[510:512] == b"\x55\xaa" and
                bps in (512, 1024, 2048, 4096) and 0 < spc <= 128 and spc & (spc - 1) == 0 and
                reserve and copies == 2 and entries and 0 < sectors * bps <= 256 * 1024)
        root = (reserve + copies * sectors) * bps
        self.base = root + (entries * 32 + bps - 1) // bps * bps
        self.unit = spc * bps
        self.count = (total * bps - self.base) // self.unit
        require(4085 <= self.count < 65525 and 2 * (self.count + 2) <= sectors * bps and
                self.base < length <= total * bps)
        first = self.read(reserve * bps, sectors * bps)
        require(first == self.read((reserve + sectors) * bps, len(first)))
        self.fat = struct.unpack_from(f"<{self.count + 2}H", first)
        require(self.fat[0] == 0xff00 | media and self.fat[1] >= 0xfff8)
        self.trimmed = length < total * bps
        if self.trimmed:
            last = max(i for i, val in enumerate(self.fat) if val)
            require(length == self.base + (last - 1) * self.unit)
        self.used = set()
        self.root = self.read(root, entries * 32)

    def read(self, start, count):
        self.source.seek(start)
        data = self.source.read(count)
        require(len(data) == count)
        return data

    def chain(self, index):
        count = 0
        while index < 0xfff8:
            require(2 <= index < min(len(self.fat), 0xfff0) and index not in self.used)
            self.used.add(index)
            count += 1
            index, current = self.fat[index], index
            yield self.base + (current - 2) * self.unit
        require(count > 0)

    def directory(self, raw, key):
        matches = [(d, c, n) for name, d, c, n in names(raw) if name == key]
        require(len(matches) == 1 and matches[0][0] and not matches[0][2])
        offsets = list(self.chain(matches[0][1]))
        require(len(offsets) * self.unit <= 1024 * 1024)
        return b"".join(self.read(offset, self.unit) for offset in offsets)


# Published alioth Global OS1.0.2.0.TKHMIXM.
# Only file names requested by the isolated 7.2 Sahara driver. Intentionally
# exclude the EFS and DDR image IDs. Check the mapping against its C table
# and the host importer on the workstation, never take a mapping from stdin.
X55 = {
    "apps.mbn": 6, "qdsp6sw.mbn": 8, "sbl1.mbn": 21, "aop.mbn": 23, "tz.mbn": 25,
    "acdb.mbn": 29, "hyp.mbn": 33, "multi_image_qti.mbn": 36, "multi_image.mbn": 37,
    "xbl_config.elf": 38, "apdp.mbn": 40, "devcfg.mbn": 41, "sec.elf": 42,
}
# These are directory sizes in the pinned public OS1.0.2.0 reference.
# A match is useful for planning, never evidence for version or signatures.
LIBRARY = {
    "cmnlib64.mdt": 20384, "cmnlib64.b00": 400, "cmnlib64.b01": 19984,
    "cmnlib64.b02": 445696, "cmnlib64.b03": 5136, "cmnlib64.b04": 288,
    "cmnlib64.b05": 32832,
}


def inspect_layout(source, length):
    """Read only the boot sector, two FATs, root, image and image/sdx55m."""
    reader = Fat16(source, length)
    image = reader.directory(reader.root, "image")
    carrier = False
    common = {}
    found = {}

    def allocated(cluster, size):
        # FAT entries only. Never follow an OEM file chain into its data.
        require(size > 0 and sum(1 for _ in reader.chain(cluster)) == (size + reader.unit - 1) // reader.unit)

    for name, directory, first, size in names(image):
        if name in LIBRARY:
            require(not directory)
            allocated(first, size)
            common[name] = size
        elif name == "modem_pr":
            carrier = directory and 2 <= first < min(len(reader.fat), 0xfff0) and not size
    modem = reader.directory(image, "sdx55m")
    for name, directory, first, size in names(modem):
        target = "xbl_config.elf" if name == "xbl_cfg.elf" else name
        if target not in X55:
            continue
        require(not directory and target not in found)
        allocated(first, size)
        found[target] = name

    ids = sorted(X55[k] for k in found)
    return {"fat_free_tail_removed": reader.trimmed, "oem_ids": ids,
            "missing_oem_ids": sorted(X55[k] for k in X55.keys() - found.keys()),
            "core_file_chains_complete": {6, 8, 21}.issubset(ids), "modem_pr_directory": carrier,
            "id38_name": found.get("xbl_config.elf"), "id38_target": "xbl_config.elf",
            "cmnlib64_entries": len(common), "cmnlib64_reference_lengths": common == LIBRARY,
            "extracted_files": 0, "board_and_region_verified": False,
            "manufacturer_signature_verified": False, "authorized_to_start": False}


if __name__ == "__main__":
    raise SystemExit("No action. This snapshot only provides the FAT16 library.")
