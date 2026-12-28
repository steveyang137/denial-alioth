"""Synthetic UIM, DMS and NAS annotations, run without a device or cache."""
import hashlib
import os
from pathlib import Path
import struct
import unittest
from unittest.mock import Mock, patch


RADIO = Path(__file__).resolve().parents[1] / "cellular/radio"
SOURCE = (RADIO / "qmi.py").read_bytes()
ADDON = (RADIO / "reasons.py").read_bytes()
QMI = {}
exec(compile(SOURCE + b"\n" + ADDON, "radio-replies", "exec"), QMI)
DETAILS, REPLY = QMI["qmi_details"], QMI["qmi_reply"]
TXN = 65535
MESSAGES = {"card": 47, "mode": 45, "serving": 36, "signal": 79, "strength": 32, "scan": 33}
CANDIDATES = {"physical": 71, "online": 46}
PHYSICAL = QMI["qmi_physical_reply"]
ONLINE = QMI["qmi_online_reply"]


def field(tag, data):
    return struct.pack("<BH", tag, len(data)) + data


def wire(kind, *fields, error=0):
    result = field(2, struct.pack("<HH", int(bool(error)), error))
    body = result + b"".join(fields)
    return struct.pack("<BHHH", 2, TXN, (MESSAGES | CANDIDATES)[kind], len(body)) + body


def application(state, length):
    return (bytes([2, state, 2, 11, 0, 0, length]) + b"!" * length + bytes([0, 2, 3, 10, 1, 3, 10]))


def slot(state, error, *apps):
    return bytes([state, 0, 0, 0, error, len(apps)]) + b"".join(apps)


def cards(*slots):
    return field(0x10, b"\xff" * 8 + bytes([len(slots)]) + b"".join(slots))


def mode(mask=None, flag=None, state=3):
    fields = [field(1, bytes([state]))]
    if mask is not None:
        fields.append(field(16, struct.pack("<H", mask)))
    if flag is not None:
        fields.append(field(17, bytes([flag])))
    return wire("mode", *fields)


def physical_entry(state, active=1, logical=1, length=0):
    return struct.pack("<IIBB", state, active, logical, length) + b"!" * length


def physical_status(*entries):
    return field(16, bytes([len(entries)]) + b"".join(entries))


class ReplyDetails(unittest.TestCase):
    def test_extension_uses_the_tested_decoder_without_requesting_anything(self):
        self.assertEqual(hashlib.sha256(SOURCE).hexdigest(),
                         "d5f7e51f3adf7ce4eaf09689c72102fa8012b6e8cc70e6fcbe67fb1b3d9a6436")
        self.assertEqual(set(QMI["QMI_SERVICES"]), set(MESSAGES))
        forbidden = Mock(side_effect=AssertionError("unexpected request"))
        with patch.dict(QMI, {"qmi_request": forbidden}):
            self.assertEqual(DETAILS("mode", TXN, mode(0)), {"offline_reason": "unspecified"})
            self.assertEqual(DETAILS("card", TXN, wire("card", cards())), {})
            self.assertEqual(DETAILS("signal", TXN, wire("signal")), {})
        forbidden.assert_not_called()

    def test_every_card_error_code_keeps_the_error_state(self):
        expected = ("unknown", "power_down", "poll", "no_atr", "voltage_mismatch",
                    "parity", "possibly_removed", "technical", "null_bytes", "sap_connected")
        for code in range(256):
            frame = wire("card", cards(slot(2, code), slot(2, 3)))
            before = REPLY("card", TXN, frame)
            self.assertEqual(before["slots"], ["error", "error"])
            labels = DETAILS("card", TXN, frame)
            self.assertEqual(labels, {"card0_reason": expected[code] if code < 10 else "unknown",
                                      "card1_reason": "no_atr"})
            self.assertEqual(REPLY("card", TXN, frame), before)

    def test_application_error_does_not_validate_card_error_byte(self):
        for length in (0, 1, 16, 255):
            first = slot(1, 3, application(6, length), application(7, 1))
            frame = wire("card", cards(first, slot(2, 6)), field(0x80, b"ignored"))
            self.assertEqual(REPLY("card", TXN, frame)["slots"], ["error", "error"])
            self.assertEqual(DETAILS("card", TXN, frame), {"card1_reason": "possibly_removed"})

    def test_invalid_unreported_absent_or_present_slots_are_never_annotated(self):
        samples = [wire("card"), wire("card", cards()), wire("card", cards(slot(0, 3))),
                   wire("card", cards(slot(1, 4, application(7, 6)), slot(255, 6))),
                   wire("card", cards(slot(2, 3)), field(0x12, bytes([1, 0])))]
        for frame in samples:
            self.assertEqual(DETAILS("card", TXN, frame), {})
        frame = wire("card", cards(slot(2, 3), slot(2, 1)), field(0x12, bytes([2, 0, 1])))
        self.assertEqual(DETAILS("card", TXN, frame), {"card1_reason": "power_down"})

    def test_offline_masks_combine_without_discarding_unknown_bits(self):
        expected = ("host_image_misconfigured", "pri_image_misconfigured",
                    "pri_version_incompatible", "device_memory_full")
        for low in range(16):
            for high in (0, 16, 0x8000, 0xfff0):
                names = [expected[i] for i in range(4) if low & (1 << i)]
                if high:
                    names.append("unknown")
                self.assertEqual(DETAILS("mode", TXN, mode(low | high)),
                                 {"offline_reason": "+".join(names) or "unspecified"})

    def test_hardware_flag_is_optional_and_independent_of_offline_mask(self):
        self.assertEqual(DETAILS("mode", TXN, mode()), {})
        for state in (0, 1, 3, 7, 255):
            for flag in (0, 1):
                result = DETAILS("mode", TXN, mode(2, flag, state))
                self.assertIs(result["hardware_restricted"], bool(flag))
                self.assertEqual("offline_reason" in result, state == 3)
            self.assertNotIn("hardware_restricted", DETAILS("mode", TXN, mode(0, state=state)))

    def test_dms_width_boolean_and_duplicate_checks(self):
        for tag, invalid in ((16, b""), (16, b"\1"), (16, b"\0\0\0"),
                             (17, b""), (17, b"\1\0"), (17, b"\2"), (17, b"\xff")):
            with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                DETAILS("mode", TXN, wire("mode", field(1, b"\3"), field(tag, invalid)))
        for extra in (field(16, b"\0\0"), field(17, b"\1")):
            with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                DETAILS("mode", TXN, wire("mode", field(1, b"\3"), extra, extra))

    def test_nas_unavailable_is_distinct_from_no_radio_and_no_measurements(self):
        for kind in ("signal", "strength", "serving", "scan"):
            for code, name in ((74, "information_unavailable"), (93, "no_radio")):
                frame = wire(kind, error=code)
                self.assertEqual(DETAILS(kind, TXN, frame), {"error_name": name})
                self.assertEqual(REPLY(kind, TXN, frame), {"ok": False, "error": code})
            self.assertEqual(DETAILS(kind, TXN, wire(kind, error=65535)), {})
        self.assertEqual(DETAILS("strength", TXN, wire("strength")), {})
        self.assertEqual(DETAILS("signal", TXN, wire("signal", field(18, b"\x80"))), {})

    def test_service_failures_cannot_smuggle_status_or_reasons(self):
        self.assertEqual(DETAILS("mode", TXN, wire("mode", field(16, b"\x08\0"),
                                                   field(17, b"\1"), error=74)), {})
        self.assertEqual(DETAILS("card", TXN, wire("card", cards(slot(2, 1)), error=93)), {})

    def test_framing_transaction_and_type_checks_precede_reason_extraction(self):
        valid = wire("card", cards(slot(2, 5)))
        for kind, txn, frame in (("mode", TXN, valid), ("card", 1, valid), ("card", 65536, valid),
                                 ("card", True, valid), ("card", 0, valid), ("card", "1", valid),
                                 ("card", TXN, bytearray(valid)), ("card", TXN, None),
                                 ("card", TXN, valid[:-1]), ("card", TXN, valid + b"\0"),
                                 ("card", TXN, wire("card", cards(slot(2, 1, b"\0" * 13)))),
                                 ("card", TXN, wire("card", cards(slot(2, 1)), field(18, b"\1\2"))),
                                 ("other", TXN, valid), ([], TXN, valid)):
            with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                DETAILS(kind, txn, frame)


class PhysicalAndOnline(unittest.TestCase):
    def test_only_the_fixed_get_slots_and_online_messages(self):
        for txn in (1, 256, TXN):
            expected = struct.pack("<BH", 0, txn)
            self.assertEqual(QMI["qmi_physical_request"](txn), expected + b"\x47\0\0\0")
            self.assertEqual(QMI["qmi_online_request"](txn), expected + b"\x2e\0\4\0\1\1\0\0")
        for kind in CANDIDATES:
            encode = QMI["qmi_" + kind + "_request"]
            with self.assertRaises(ValueError):
                QMI["qmi_request"](kind, 1)
            for bad in (True, 0, -1, 65536, None, "1", 1.0):
                with self.assertRaises(ValueError):
                    encode(bad)
            with self.assertRaises(TypeError):
                encode(1, 3)
            with self.assertRaises(TypeError):
                encode(1, mode=0)

    def test_physical_unknown_is_zero_and_absent_is_one(self):
        for state, expected in ((0, "unknown"), (1, "absent"), (2, "present"),
                                (3, "unknown"), (257, "unknown"), (0xffffffff, "unknown")):
            status = physical_status(physical_entry(state), physical_entry(1, active=0, logical=0))
            self.assertEqual(PHYSICAL(TXN, wire("physical", status)),
                             {"ok": True, "slots": [expected, "absent"]})
        for active in (2, 256, 0xffffffff):
            status = physical_status(physical_entry(1, active=active))
            self.assertEqual(PHYSICAL(TXN, wire("physical", status))["slots"], ["unknown"])

    def test_optional_data_is_skipped_and_contradictions_cannot_confirm_absence(self):
        for length in (1, 10, 255):
            state = physical_status(physical_entry(1, length=length), physical_entry(2, length=length))
            data = wire("physical", field(17, b"\x80!!"), state, field(18, b"\xff!!!"))
            self.assertEqual(PHYSICAL(TXN, data), {"ok": True, "slots": ["unknown", "present"]})
        two = physical_status(physical_entry(1), physical_entry(1, logical=2))
        self.assertEqual(PHYSICAL(TXN, wire("physical", two))["slots"], ["absent", "absent"])

    def test_only_the_reported_number_of_slots_is_returned(self):
        self.assertEqual(PHYSICAL(TXN, wire("physical")), {"ok": True, "slots": []})
        self.assertEqual(PHYSICAL(TXN, wire("physical", physical_status()))["slots"], [])
        single = physical_status(physical_entry(1))
        self.assertEqual(PHYSICAL(TXN, wire("physical", single))["slots"], ["absent"])
        triple = physical_status(*[physical_entry(1)] * 3)
        with self.assertRaises(ValueError):
            PHYSICAL(TXN, wire("physical", triple))

    def test_truncated_slot_records_lengths_and_duplicate_fields_are_rejected(self):
        status = physical_status(physical_entry(2, length=10), physical_entry(1))
        value = status[3:]
        for broken in [*(value[:i] for i in range(len(value))), value + b"\0"]:
            with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                PHYSICAL(TXN, wire("physical", field(16, broken)))
        with self.assertRaises(ValueError):
            PHYSICAL(TXN, wire("physical", status, status))

    def test_control_acknowledgement_never_asserts_current_mode(self):
        self.assertEqual(ONLINE(TXN, wire("online")), {"ok": True})
        for kind, parse in (("online", ONLINE), ("physical", PHYSICAL)):
            frame = wire(kind, physical_status(physical_entry(1)), error=52)
            self.assertEqual(parse(TXN, frame), {"ok": False, "error": 52})

    def test_transaction_type_result_and_response_scope(self):
        for kind, parse in (("online", ONLINE), ("physical", PHYSICAL)):
            fine = wire(kind)
            for code in (0, False, TXN - 1, 65536, float(TXN)):
                with self.assertRaises(ValueError):
                    parse(code, fine)
            for invalid in (b"", None, bytearray(fine), fine[1:], fine[:-1], fine + b"\0",
                            b"\4" + fine[1:], wire("mode"), wire("card"),
                            wire("physical" if kind == "online" else "online"),
                            wire(kind, field(2, b"\0" * 4)), wire(kind, b"\x12\1"),
                            wire(kind, b"\x11\x05\x00\0"), fine[:-4] + b"\1\0\0\0",
                            fine[:-4] + b"\0\0\1\0", fine[:5] + b"\0\0"):
                with self.assertRaisesRegex(ValueError, "^qmi_format$"):
                    parse(TXN, invalid)


def arm64_libqmi_comparison():
    """Decode synthetic UIM, DMS and NAS messages from the stock ABI."""
    import ctypes as c
    import platform

    if not __debug__ or platform.machine() != "aarch64":
        raise RuntimeError("comparison requires ARM64 with checks enabled")
    lib = c.CDLL("/arm/usr/lib/libqmi-glib.so.5.12.0")
    ptr, byte, word, size, num = c.c_void_p, c.c_uint8, c.c_uint16, c.c_size_t, c.c_int

    def entry(name, result, *args):
        func = getattr(lib, name)
        func.argtypes, func.restype = args, result
        return func

    new = entry("qmi_message_new", ptr, num, byte, word, word)
    respond = entry("qmi_message_response_new", ptr, ptr, num)
    add = entry("qmi_message_add_raw_tlv", num, ptr, byte, c.c_char_p, size, ptr)
    raw = entry("qmi_message_get_data", ptr, ptr, c.POINTER(size), ptr)
    describe = entry("qmi_message_get_printable_full", ptr, ptr, ptr, c.c_char_p)
    unref = entry("qmi_message_unref", None, ptr)
    free = entry("g_free", None, ptr)

    def data(message):
        length = size()
        buf = raw(message, c.byref(length), None)
        assert buf
        return c.string_at(buf, length.value)

    def compare(kind, service, error, fields, expected):
        request = new(service, 1, TXN, MESSAGES[kind])
        assert request
        response = respond(request, error)
        assert response
        for tag, value in fields.items():
            assert add(response, tag, value, len(value), None)
        annotated = DETAILS(kind, TXN, data(response))
        raw_text = describe(response, None, b"")
        assert raw_text
        translation = c.string_at(raw_text).decode()
        assert expected in translation
        free(raw_text)
        unref(response)
        unref(request)
        return annotated

    for code, label in enumerate(("unknown", "power-down", "poll", "no-atr-received",
                                  "voltage-mismatch", "parity", "possibly-removed", "technical")):
        tag = {16: cards(slot(2, code))[3:]}
        result = compare("card", 11, 0, tag, f"error_code = '{label}'")
        assert result["card0_reason"] == label.removesuffix("-received").replace("-", "_")
    names = ("host-image-misconfiguration", "pri-image-misconfiguration",
             "pri-version-incompatible", "device-memory-full")
    for mask in (0, 1, 2, 4, 8, 15):
        active = [name for i, name in enumerate(names) if mask & (1 << i)]
        restriction = mask & 1
        fields = {1: b"\3", 16: struct.pack("<H", mask), 17: bytes([restriction])}
        result = compare("mode", 2, 0, fields, "translated = " + (", ".join(active) or "(null)"))
        assert result["hardware_restricted"] is bool(restriction)
        assert result["offline_reason"] == ("+".join(active).replace("-", "_")
                                              .replace("misconfiguration", "misconfigured") or "unspecified")
    for code, label in ((74, "InformationUnavailable"), (93, "NoRadio")):
        result = compare("signal", 3, code, {}, "FAILURE: " + label)
        assert result["error_name"].replace("_", "") == label.lower()
    # Local message constructors and decoders only. No QmiDevice is created.
    for kind, service in (("physical", 11), ("online", 2)):
        outgoing = new(service, 1, TXN, CANDIDATES[kind])
        assert outgoing
        if kind == "online":
            assert add(outgoing, 1, b"\0", 1, None)
        assert data(outgoing) == QMI["qmi_" + kind + "_request"](TXN)
        incoming = respond(outgoing, 0)
        assert incoming
        if kind == "physical":
            slots = physical_status(physical_entry(1), physical_entry(2, logical=2))[3:]
            assert add(incoming, 16, slots, len(slots), None)
            assert PHYSICAL(TXN, data(incoming)) == {"ok": True, "slots": ["absent", "present"]}
            labels = (b"Get Slot Status", b"physical_card_status = 'absent'", b"physical_card_status = 'present'")
            raw_text = describe(incoming, None, b"")
        else:
            assert ONLINE(TXN, data(incoming)) == {"ok": True}
            labels = (b"Set Operating Mode", b"translated = online")
            raw_text = describe(outgoing, None, b"")
        assert raw_text and all(label in c.string_at(raw_text) for label in labels)
        free(raw_text)
        unref(incoming)
        unref(outgoing)


if os.environ.get("ALIOTH_X55_E2E") == "1":
    class Arm64Reasons(unittest.TestCase):
        def test_libqmi_decodes_synthetic_reasons(self):
            import runpy
            import sys
            import tempfile
            root = RADIO.parents[1]
            target = root / "build/sysroot/usr"
            with patch.object(sys, "path", sys.path.copy()):
                panel = runpy.run_path(str(root / "scripts/build-alioth-panel120.py"))
            panel["pinned"](root / "build/host-root/usr/bin/qemu-aarch64",
                            "05656008dd72be1c4bf700ffba54a3c6cdbcbde3b669cb16860f096ef3e5a381")
            panel["pinned"](target / "bin/python3.14",
                            "c6bc1ef497b896b7575c546b13f9bafe52e2066f184fdd3fec6af4b5b6349947")
            panel["pinned"](target / "lib/libqmi-glib.so.5.12.0",
                            "20d572456a40123639950251b9a32d58e29b568cba2a5ded6bf8bfe443668484")
            with tempfile.TemporaryDirectory(dir=root / "build") as tmp:
                work = Path(tmp)
                (work / "tests").mkdir()
                (work / "cellular/radio").mkdir(parents=True)
                (work / "tests/test.py").write_bytes(Path(__file__).read_bytes())
                (work / "cellular/radio/qmi.py").write_bytes(SOURCE)
                (work / "cellular/radio/reasons.py").write_bytes(ADDON)
                panel["sandbox"](
                    work, "--ro-bind", target, "/arm/usr", "--symlink", "usr/lib", "/arm/lib",
                    "--chdir", "/stage", "/usr/bin/qemu-aarch64", "-L", "/arm",
                    "/arm/usr/bin/python3.14", "-IB", "-c",
                    "import runpy; runpy.run_path('/stage/tests/test.py')['arm64_libqmi_comparison']()")


if __name__ == "__main__":
    unittest.main()
