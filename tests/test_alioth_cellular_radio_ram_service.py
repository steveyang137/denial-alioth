"""Synthetic datagrams for the two volatile objects. No modem or volume."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import Mock, patch


RADIO = Path(__file__).resolve().parents[1] / "cellular/radio"
LIB = compile("\n".join((RADIO / name).read_text() for name in ("pr_service.py", "ram_service.py")),
              "synthetic-service", "exec")
MCFG = b"/readwrite/mcfg.tmp"
CHECK = b"/readwrite/server_check.txt"
STOCK = b"/readonly/firmware/image/modem_pr/so/sample.mbn"
LIMIT = 128 * 1024
RRQ, WRQ = b"\x00\x01", b"\x00\x02"
END = b"\x00\x05\x00\x09end\x00"


def fields(*items):
    return b"\0".join((*items, b""))


def request(op, path=MCFG, *options, mode=b"octet"):
    return op + fields(path, mode, *options)


def ack(n):
    return b"\0\4" + n.to_bytes(2, "big")


def data(n, block):
    return b"\0\3" + n.to_bytes(2, "big") + block


def oack(*options):
    return b"\0\6" + fields(*options)


class RamServiceTest(unittest.TestCase):
    def setUp(self):
        self.stock_read = Mock(return_value=b"stock")
        self.lib = {"pr_read": self.stock_read}
        exec(LIB, self.lib)
        self.files = {"so/sample.mbn": (5,)}
        self.reader = object()
        self.service = self.lib["RamService"](self.reader, self.files)
        self.addCleanup(self.service.close)
        self.send = self.service.handle
        self.mcfg = self.service.objects["ram_mcfg"]
        self.check = self.service.objects["ram_check"]

    def refused(self, message, code, token=1, now=0):
        self.assertEqual(self.send(token, message, now),
                         [b"\0\5" + code.to_bytes(2, "big") + b"refused\0", b""])

    def erased(self, obj):
        self.assertIsNone(obj.size)
        self.assertEqual(obj.buffer, bytes(LIMIT))

    def put(self, path, content, token=1):
        self.assertEqual(self.send(token, request(WRQ, path), 0), [ack(0)])
        for n, pos in enumerate(range(0, len(content) + 1, 512), 1):
            block = content[pos:pos + 512]
            expected = [ack(n)] if len(block) == 512 else [ack(n), b""]
            self.assertEqual(self.send(token, data(n, block), 0), expected)

    def test_round_trip_single_token_eight_reused_for_both_objects(self):
        with patch("builtins.open", side_effect=AssertionError("unexpected file access")):
            for path, value in ((MCFG, b"\xff\0\x01"), (CHECK, b"server"), (MCFG, b"")):
                self.put(path, value, 8)
                self.assertEqual(self.send(8, request(RRQ, path), 0), [data(1, value)])
                self.assertEqual(self.send(8, ack(1), 0), [b""])
        self.stock_read.assert_not_called()
        self.assertEqual(self.files, {"so/sample.mbn": (5,)})
        report = self.service.summary()
        for field in ("wrq", "written", "rrq", "read"):
            self.assertEqual(report["ram_mcfg_" + field], 2)
            self.assertEqual(report["ram_check_" + field], 1)
        for field in ("active", "data_bytes", "data_packets", "completed", "rrq", "pr_opened"):
            self.assertEqual(report[field], 0)

    def test_no_other_names_or_modes_even_for_similar_or_read_only_keys(self):
        for path in (b"", CHECK.upper(), MCFG.upper(), b"mcfg.tmp", b"/readwrite/mcfg.tmp/",
                     MCFG + b".bak", CHECK + b" ", MCFG[1:], b"/readwrite//mcfg.tmp",
                     b"/readwrite/../mcfg.tmp", b"/readwrite/mcfg.tmp\xff", b"/readwrite/a",
                     b"/readwrite/./server_check.txt", b"/readwrite\\server_check.txt"):
            for op in (WRQ, RRQ):
                self.refused(request(op, path), 2)
        self.refused(request(WRQ, STOCK), 2)
        self.refused(WRQ, 2)
        self.refused(RRQ, 2)
        self.refused(request(WRQ, CHECK, mode=b"netascii"), 4)
        self.refused(request(WRQ, CHECK, mode=b""), 4)
        self.refused(request(WRQ, CHECK)[:-1], 4)
        self.refused(request(WRQ, MCFG, b"unknown", b"x" * 512), 2)
        self.stock_read.assert_not_called()
        self.erased(self.mcfg)
        self.erased(self.check)
        self.assertGreater(self.service.summary()["ram_denied"], 0)

    def test_wrq_oack_single_block_window_known_and_unknown_size(self):
        for name in (b"WSize", b"windowsize"):
            wrq = request(WRQ, MCFG, b"BlkSize", b"7680", name, b"10", b"timeoutms", b"300",
                          b"tsize", b"1021", b"extra", b"ignored", mode=b"Octet")
            self.assertEqual(self.send(3, wrq, 0), [oack(b"blksize", b"1020", name.lower(), b"1",
                                                         b"timeoutms", b"300", b"tsize", b"1021")])
            self.assertEqual(self.send(3, data(1, bytes(1020)), 0), [ack(1)])
            self.assertEqual(self.send(3, data(2, b"-"), 0), [ack(2), b""])
        self.assertEqual(self.send(3, request(WRQ, CHECK, b"tsize", b"0"), 0), [ack(0)])
        self.assertEqual(self.send(3, data(1, b"unknown size"), 0), [ack(1), b""])
        self.assertEqual(self.send(3, request(RRQ, CHECK), 0), [data(1, b"unknown size")])

    def test_options_reject_offsets_overruns_duplicate_or_malformed_fields(self):
        for opts in ((b"seek", b"1"), (b"rsize", b"12"), (b"tsize", b"131073"),
                     (b"tsize", b"-1"), (b"tsize", b"1", b"TSIZE", b"1"), (b"blksize", b"7"),
                     (b"blksize", b"65465"), (b"timeoutms", b"0"), (b"timeout", b"256"),
                     (b"timeout", b"1", b"timeoutms", b"1000"), (b"windowsize", b"65536"),
                     (b"wsize", b"0"), (b"wsize", b"1", b"windowsize", b"1"),
                     (b"tsize",), (b"extra option", b"1"), (b"x", b"")):
            with self.subTest(opts=opts):
                self.refused(request(WRQ, MCFG, *opts), 8)
        for block in (b"too long", b""):
            self.send(1, request(WRQ, MCFG, b"tsize", b"1"), 0)
            self.refused(data(1, block), 3)
            self.erased(self.mcfg)
        self.assertEqual(self.service.summary()["ram_mcfg_written"], 0)

    def test_exact_limit_needs_final_empty_block_and_overrun_discards_all(self):
        for token, path in enumerate((MCFG, CHECK), 1):
            obj = self.mcfg if path == MCFG else self.check
            buf = obj.buffer
            content = bytes(range(256)) * 512
            self.put(path, content, token)
            self.assertIs(obj.buffer, buf)
            self.assertEqual(obj.buffer, content)
            query = request(RRQ, path, b"blksize", b"8192", b"wsize", b"4", b"tsize", b"0")
            self.assertEqual(self.send(token, query, 0),
                             [oack(b"blksize", b"8192", b"wsize", b"1", b"tsize", b"131072")])
            for i in range(17):
                self.assertEqual(self.send(token, ack(i), 0), [data(i + 1, content[i*8192:(i+1)*8192])])
            self.assertEqual(self.send(token, ack(17), 0), [b""])
            self.send(token, request(WRQ, path), 0)
            self.erased(obj)
            for n in range(1, 257):
                self.assertEqual(self.send(token, data(n, b"x" * 512), 0), [ack(n)])
            self.refused(request(RRQ, path), 2, token=8)
            self.refused(data(257, b"x"), 3, token=token)
            self.erased(obj)
            self.assertIs(obj.buffer, buf)
            self.refused(request(RRQ, path), 1, token=8)

    def test_duplicate_writes_and_reads_do_not_advance_or_extend_deadline(self):
        wrq = request(WRQ, MCFG, b"blksize", b"8")
        first = [oack(b"blksize", b"8")]
        self.assertEqual(self.send(1, wrq, 0), first)
        self.assertEqual(self.send(1, wrq, 0), first)
        chunk = data(1, b"abcdefgh")
        self.assertEqual(self.send(1, chunk, 0), [ack(1)])
        self.assertEqual(self.send(1, chunk, 0), [ack(1)])
        self.assertEqual(self.send(1, wrq, 0), [ack(1)])
        self.assertEqual(self.send(1, data(2, b"i"), 0), [ack(2), b""])
        self.refused(data(2, b"i"), 5)
        query = request(RRQ, MCFG, b"blksize", b"8")
        self.assertEqual(self.send(2, query, 0), first)
        self.assertEqual(self.send(2, query, 0), first)
        self.assertEqual(self.send(2, ack(0), 0), [chunk])
        self.assertEqual(self.send(2, ack(0), 0), [chunk])
        self.assertEqual(self.send(2, ack(1), 0), [data(2, b"i")])
        self.assertEqual(self.send(2, ack(0), 0), [])
        self.assertEqual(self.send(2, ack(2), 0), [b""])
        self.assertEqual(self.service.summary()["ram_mcfg_written"], 1)
        self.assertEqual(self.service.summary()["ram_replayed"], 5)
        self.send(1, wrq, 1)
        self.send(1, chunk, 2)
        self.send(1, chunk, 4.9)
        self.assertEqual(self.service.expire(5), [1])
        self.erased(self.mcfg)

    def test_bad_data_numbers_lengths_or_conflicting_replays_abort_write(self):
        for msg in (data(0, b""), data(1, b"changed!"), data(1, b"x"), data(2, bytes(9)),
                    data(3, b""), data(65535, b"!"), b"\0\3\0", ack(1)):
            self.send(1, request(WRQ, MCFG, b"blksize", b"8"), 0)
            self.send(1, data(1, b"original"), 0)
            self.refused(msg, 4)
            self.erased(self.mcfg)
        self.send(1, request(WRQ, MCFG, b"blksize", b"1024"), 0)
        self.refused(data(1, bytes(1021)), 4)
        self.assertEqual(self.service.summary()["ram_aborted"], 9)

    def test_concurrent_reader_writer_isolation_and_immediate_token_reuse(self):
        self.send(1, request(WRQ), 0)
        self.send(1, data(1, b"x" * 512), 0)
        self.refused(request(WRQ), 2, token=2)
        self.refused(request(RRQ), 2, token=2)
        self.put(CHECK, b"other", 2)
        self.assertEqual(self.send(1, data(2, b"tail"), 0), [ack(2), b""])
        for token in range(1, 8):
            self.assertEqual(self.send(token, request(RRQ, CHECK), 0), [data(1, b"other")])
        self.refused(request(WRQ, CHECK), 2, token=8)
        self.send(8, request(WRQ), 0)
        self.assertEqual(self.service.summary()["active"], 8)
        for token in range(1, 8):
            self.assertEqual(self.send(token, ack(1), 0), [b""])
        self.refused(request(RRQ, STOCK), 2, token=8)
        self.erased(self.mcfg)
        self.stock_read.assert_not_called()
        self.assertEqual(self.send(8, request(RRQ, CHECK), 0), [data(1, b"other")])
        self.refused(ack(2), 4, token=8)
        self.assertEqual(self.send(8, request(RRQ, CHECK), 0), [data(1, b"other")])

    def test_range_and_stat_only_never_expose_the_unwritten_tail(self):
        self.put(MCFG, b"0123456789")
        for seek, length in ((2, 8), (9, 1), (10, 0)):
            s = str(seek).encode()
            query = request(RRQ, MCFG, b"rsize", b"200000", b"seek", s)
            self.assertEqual(self.send(2, query, 0), [oack(b"rsize", str(length).encode(), b"seek", s)])
            self.assertEqual(self.send(2, ack(0), 0), [data(1, b"0123456789"[seek:])])
            self.assertEqual(self.send(2, ack(1), 0), [b""])
        self.refused(request(RRQ, MCFG, b"seek", b"11"), 8)
        self.refused(request(RRQ, MCFG, b"tsize", b"10"), 8)
        self.assertEqual(self.send(1, request(RRQ, MCFG, b"tsize", b"0"), 0), [oack(b"tsize", b"10")])
        self.assertEqual(self.send(1, END, 0), [b""])
        self.assertEqual(self.service.summary()["ram_stat_done"], 1)
        self.assertEqual(self.service.summary()["ram_mcfg_read"], 3)

    def test_interruption_timeout_and_close_wipe_staging_and_committed_buffers(self):
        self.put(CHECK, b"original")
        self.send(1, request(WRQ), 0)
        self.send(1, data(1, b"x"*512), 0)
        self.assertEqual(self.send(1, END, 0), [b""])
        self.erased(self.mcfg)
        self.send(2, request(WRQ, MCFG, b"timeout", b"2"), 1)
        self.send(2, data(1, b"x"*512), 2)
        self.assertEqual(self.send(2, data(2, b"tail"), 8), [b""])
        self.erased(self.mcfg)
        self.send(3, request(WRQ), 8)
        self.send(3, data(1, b"x"*512), 8)
        self.send(4, request(RRQ, CHECK), 8)
        self.service.close()
        self.service.close()
        self.erased(self.mcfg)
        self.erased(self.check)
        self.assertEqual(self.service.summary()["active"], 0)
        with self.assertRaises(ValueError):
            self.service.expire(9)
        with self.assertRaises(ValueError):
            self.send(1, request(RRQ), 9)

    def test_verified_reads_are_separate_and_failure_erases_every_object(self):
        self.put(MCFG, b"secret")
        self.send(1, request(WRQ, CHECK), 0)
        self.send(1, data(1, b"!" * 512), 0)
        self.assertEqual(self.send(2, request(RRQ, STOCK), 0), [data(1, b"stock")])
        self.stock_read.assert_called_once_with(self.reader, self.files, "so/sample.mbn", 0, 5)
        self.assertEqual(self.send(2, ack(1), 0), [b""])
        self.stock_read.side_effect = OSError("sensitive")
        with self.assertRaisesRegex(ValueError, "^verified read failed$"):
            self.send(2, request(RRQ, STOCK), 0)
        self.assertTrue(self.service.closed)
        self.erased(self.mcfg)
        self.erased(self.check)
        report = self.service.summary()
        self.assertEqual((report["completed"], report["data_bytes"], report["data_packets"]), (1, 5, 1))

    def test_only_counters_leave_service_and_transport_types_are_strict(self):
        out = StringIO()
        with redirect_stderr(out), redirect_stdout(out):
            self.put(MCFG, b"sensitive")
            self.send(8, request(RRQ, MCFG), 0)
            self.send(8, b"\0\5\0\1sensitive\0", 0)
            self.refused(request(WRQ, b"/readwrite/sensitive"), 2)
        self.assertEqual(out.getvalue(), "")
        result = self.service.summary()
        self.assertTrue(all(type(n) is int and n >= 0 for n in result.values()))
        self.assertFalse(any(s in str(result) for s in ("sensitive", ".tmp", ".txt", "readwrite")))
        self.assertEqual({key for key in result if "bytes" in key}, {"data_bytes"})
        result["active"] = 100
        self.assertEqual(self.service.summary()["active"], 0)
        for token in (0, 9, True, 2.0, "2", None):
            with self.assertRaises(ValueError):
                self.send(token, request(WRQ), 0)
        for value in (None, bytearray(), memoryview(b"")):
            with self.assertRaises(ValueError):
                self.send(1, value, 0)
        for now in (-1, False, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                self.service.expire(now)


if __name__ == "__main__":
    unittest.main()
