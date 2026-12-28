"""X55M OEM loading on a synthetic FAT16 volume only."""
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OEM = runpy.run_path(str(ROOT / "cellular/firmware/oem.py"))
FIX = runpy.run_path(str(ROOT / "tests/test_alioth_stock_modem.py"))
BASE, UNIT = FIX["BASE"], FIX["SECTOR"]
record, long_record, chain = FIX["record"], FIX["long_record"], FIX["chain"]
inspect, stage, images = OEM["inspect_oem"], OEM["stage_oem"], OEM["X55"]
SIZES = {6: 743, 8: UNIT}


def at(cluster):
    return BASE + (cluster - 2) * UNIT


def payload(number):
    return bytes([number]) * SIZES.get(number, number)


def volume(alias="xbl_cfg.elf", extra=b""):
    # The FAT16 fixture has 4185 sectors. Its first five files are replaced.
    data = FIX["volume"]().ljust(4185 * UNIT, b"\0")
    chain(data, 3, 11)
    chain(data, 11, 0xffff)
    rows = bytearray()
    for i, (target, number) in enumerate(images.items(), 12):
        name = alias if number == 38 else target
        if len(name.split(".")[0]) > 8:
            rows.extend(long_record(name, f"LONG~{i}.MBN", i))
        else:
            rows.extend(record(name, i))
        content = payload(number)
        struct.pack_into("<I", rows, len(rows) - 4, len(content))
        data[at(i):at(i + 1)] = content[:UNIT].ljust(UNIT, b"!")
        chain(data, i, 0xffff)
        if len(content) > UNIT:
            chain(data, i, 40)
            chain(data, 40, 0xffff)
            data[at(40):at(41)] = content[UNIT:].ljust(UNIT, b"!")
    for index, name in enumerate(("efs1.bin", "efs2.bin", "efs3.bin", "mdmddr.mbn"), 30):
        rows.extend(record(name, index))
        chain(data, index, 0xffff)
    rows.extend(extra)
    rows = rows.ljust(UNIT * 2, b"\0")
    data[at(3):at(4)] = rows[:UNIT]
    data[at(11):at(12)] = rows[UNIT:]
    return data


class SyntheticVolume(io.FileIO):
    """All reads must be metadata or the exact bytes of an allowed file."""
    metadata_only = False

    def read(self, count=-1):
        pos = self.tell()
        if count <= 0:
            raise AssertionError("unexpected unbounded read")
        if pos + count > at(4) and not (pos == at(11) and count == UNIT):
            sizes = {at(i): min(len(payload(n)), UNIT) for i, n in enumerate(images.values(), 12)}
            sizes[at(40)] = len(payload(6)) - UNIT
            if self.metadata_only or sizes.get(pos) != count:
                raise AssertionError("unexpected data read")
        return super().read(count)


class OemImages(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.base = Path(work.name)
        self.image = self.base / "synthetic.fat"
        self.out = self.base / "sdx55m"
        self.out.mkdir(mode=0o700)
        self.data = volume()

    def source(self, data=None):
        self.image.write_bytes(self.data if data is None else data)
        return SyntheticVolume(self.image, "rb")

    def test_read_only_exact_payloads_and_two_id38_spellings(self):
        self.assertEqual(set(images), FIX["FW"]["OEM"])
        self.assertEqual(len(images), 13)
        self.assertTrue(set(images.values()).isdisjoint({16, 17, 20, 34}))
        digests = set()
        for alias in ("xbl_cfg.elf", "xbl_config.elf"):
            data = volume(alias)
            with self.source(data) as src:
                report = inspect(src, len(data))
                self.assertFalse(list(self.out.iterdir()))
                files = report["files"]
                self.assertEqual(files.keys(), images.keys())
                canonical = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
                self.assertEqual(report["set_sha256"], hashlib.sha256(canonical).hexdigest())
                digests.add(report["set_sha256"])
                self.assertEqual(report["total_bytes"], sum(len(payload(i)) for i in images.values()))
                dest = self.base / alias
                dest.mkdir(mode=0o700)
                self.assertEqual(stage(src, len(data), json.loads(json.dumps(report)), dest), report)
                self.assertEqual(set(os.listdir(dest)), images.keys())
                for name, number in images.items():
                    content = payload(number)
                    self.assertEqual(files[name], {"source": alias if number == 38 else name,
                                                  "id": number, "size": len(content),
                                                  "sha256": hashlib.sha256(content).hexdigest()})
                    self.assertEqual((dest / name).read_bytes(), content)
                    self.assertEqual(stat.S_IMODE((dest / name).stat().st_mode), 0o400)
            self.assertEqual(self.image.read_bytes(), data)
        self.assertEqual(len(digests), 2)

    def test_embedded_reader_without_paths_or_repository_imports(self):
        embedded = {key: FIX["TEST"]["FAT"][key] for key in ("Fat16", "names", "require", "X55")}
        exec((ROOT / "cellular/firmware/oem.py").read_text(), embedded)
        with self.source() as src:
            expected = inspect(src, len(self.data))
            self.assertEqual(embedded["inspect_oem"](src, len(self.data)), expected)
            self.assertEqual(embedded["stage_oem"](src, len(self.data), expected, self.out), expected)

    def malformed(self, data):
        with self.source(data) as src, self.assertRaises(ValueError):
            src.metadata_only = True
            inspect(src, len(data))

    def test_ambiguous_missing_or_oversized_set_never_reads_data(self):
        self.malformed(volume(extra=long_record("xbl_config.elf", "DUP~1.ELF", 29)))
        for pos, byte in ((0, 0xe5), (11, 16)):
            data = self.data.copy()
            data[at(3) + pos] = byte
            self.malformed(data)
        for size in (0, UNIT, 2 * UNIT + 1, 0xffffffff):
            data = self.data.copy()
            struct.pack_into("<I", data, at(3) + 28, size)
            self.malformed(data)
        total = sum(len(payload(i)) for i in images.values())
        with patch.dict(inspect.__globals__, {"_OEM_LIMIT": total - 1}):
            self.malformed(self.data)

    def test_corrupt_fat_external_links_and_truncated_volume(self):
        for first, link in ((12, 12), (12, 0xfff7), (12, 3), (12, 13), (29, 40), (40, 12)):
            data = self.data.copy()
            chain(data, first, link)
            self.malformed(data)
        self.malformed(volume(extra=record("unknown", 14)))
        self.malformed(self.data[:at(41)])
        data = self.data.copy()
        data[FIX["FAT2"] + 24] ^= 1
        self.malformed(data)

    def test_reject_writable_descriptor_and_wrong_size(self):
        with self.source() as src, self.assertRaises(ValueError):
            inspect(src, len(self.data) - 1)
        with self.image.open("r+b") as src, self.assertRaises(ValueError):
            inspect(src, len(self.data))
        fd = os.open(self.image, os.O_RDWR)
        with os.fdopen(fd, "rb") as src, self.assertRaises(ValueError):
            inspect(src, len(self.data))

    def test_manifest_and_source_changes_prevent_every_write(self):
        with self.source() as src:
            original = inspect(src, len(self.data))
            for edit in (lambda m: m.update(set_sha256="0" * 64),
                         lambda m: m["files"].pop("sec.elf"),
                         lambda m: m["files"].update({"../other": {}}),
                         lambda m: m["files"]["sbl1.mbn"].update(size=21.0),
                         lambda m: m["files"]["apps.mbn"].update(sha256="0" * 64)):
                expected = json.loads(json.dumps(original))
                edit(expected)
                with self.assertRaises(ValueError):
                    stage(src, len(self.data), expected, self.out)
                self.assertFalse(list(self.out.iterdir()))
        self.data[at(40)] ^= 1
        with self.source() as src, self.assertRaises(ValueError):
            stage(src, len(self.data), original, self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_existing_entries_links_and_nonprivate_directory_rejected(self):
        alias = self.base / "alias"
        alias.symlink_to(self.base)
        link = self.base / "link"
        link.symlink_to(self.out)
        with self.source() as src:
            expected = inspect(src, len(self.data))
            for path in (alias / self.out.name, link, self.out / ".." / self.out.name, Path(".")):
                with self.assertRaises((OSError, ValueError)):
                    stage(src, len(self.data), expected, path)
            self.out.chmod(0o750)
            with self.assertRaises(ValueError):
                stage(src, len(self.data), expected, self.out)
            self.out.chmod(0o700)
            named = self.out / "apps.mbn"
            named.symlink_to(self.image)
            with self.assertRaises(ValueError):
                stage(src, len(self.data), expected, self.out)
            named.unlink()
            named.write_bytes(b"keep")
            with self.assertRaises(ValueError):
                stage(src, len(self.data), expected, self.out)
            self.assertEqual(named.read_bytes(), b"keep")
            self.assertEqual(self.image.read_bytes(), self.data)

    def test_changed_bytes_during_copy_and_readback_clean_up_partial_set(self):
        with self.source() as src:
            expected = inspect(src, len(self.data))
            calls = 0
            original = src.read

            def changed(count):
                nonlocal calls
                last = src.tell() == at(24)
                data = original(count)
                if last:
                    calls += 1
                    if calls == 2:
                        return bytes(count)
                return data

            with patch.object(src, "read", changed), self.assertRaises(ValueError):
                stage(src, len(self.data), expected, self.out)
            self.assertEqual(calls, 2)
            self.assertFalse(list(self.out.iterdir()))
            with patch.object(hashlib, "file_digest", return_value=hashlib.sha256()) as digest, \
                    self.assertRaises(ValueError):
                stage(src, len(self.data), expected, self.out)
            digest.assert_called_once()
            self.assertFalse(list(self.out.iterdir()))

    def test_late_conflict_preserves_unrelated_file(self):
        original = os.open
        conflict = self.out / "sec.elf"

        def create_competing_file(path, flags, *args, **kwargs):
            if path == conflict.name and flags & os.O_CREAT:
                conflict.write_bytes(b"keep")
            return original(path, flags, *args, **kwargs)

        with self.source() as src:
            expected = inspect(src, len(self.data))
            with patch.object(os, "open", create_competing_file), self.assertRaises(FileExistsError):
                stage(src, len(self.data), expected, self.out)
            self.assertEqual(list(self.out.iterdir()), [conflict])
            self.assertEqual(conflict.read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
