"""Bounded, synchronous no-SIM control trial. No shared QRTR or network sockets."""
import errno
from contextlib import closing
import ctypes
import os
import re
import stat
import struct
import time

PR_CONFIG = RADIO_DRIVER / "configuration"
PR_LIMIT = 405


def pr_protect():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Keep temporary request buffers in this root process's working set.
    # Its lifetime is one SSH command, ending in normal reboot.
    ensure(ctypes.CDLL(None).mlockall(1 | 2) == 0, "memory_lock")


def pr_daily():
    """Preflight only the public factory tree before committing to a reboot."""
    handset(trial=False)
    supply()
    pr_protect()
    with open_source(partition("modem_b")) as stream:
        reader, plan = pr_plan(stream, MODEM_BYTES)
        files = _pr_verify(reader, plan)
        ensure(len(files) == PR_COUNT, "configuration_tree")
    supply()


def pr_endpoint():
    st = PR_CONFIG.lstat()
    ensure(stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600 and st.st_uid == 0,
           "configuration_mode")


def pr_receive():
    fd = os.open(PR_CONFIG, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        data = os.read(fd, 4096)
    except BlockingIOError:
        return None
    finally:
        os.close(fd)
    ensure(re.fullmatch(rb"(?:[0-9a-f]{2}){3,1025}\n", data), "configuration_encoding")
    return bytes.fromhex(data.decode("ascii"))


def pr_send(token, packet):
    # A 4 KiB sysfs write accommodates 2000 data bytes and the header in hex.
    # All fragments of one packet are sent before receiving another token.
    ensure(1 <= token <= 8 and len(packet) <= 8196, "configuration_reply")
    for offset in range(0, max(1, len(packet)), 2000):
        part = packet[offset:offset + 2000]
        action = 0 if not part else 2 if offset + len(part) == len(packet) else 1
        body = struct.pack("<BBH", token, action, offset) + part
        wire = body.hex().encode("ascii") + b"\n"
        until = time.monotonic() + 0.85
        while True:
            fd = os.open(PR_CONFIG, os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
            try:
                ensure(os.write(fd, wire) == len(wire), "configuration_short_write")
                break
            except OSError as exc:
                if exc.errno not in (errno.EAGAIN, errno.EBUSY):
                    raise
                ensure(time.monotonic() < until, "configuration_flow")
                time.sleep(0.002)
            finally:
                os.close(fd)


def pr_request(kind, txn):
    if kind == "physical":
        return b"\x0b" + qmi_physical_request(txn)
    if kind == "enable":
        return b"\x02" + qmi_online_request(txn)
    return bytes([QMI_SERVICES[kind]]) + qmi_request(kind, txn)


def pr_decoded(kind, txn, raw):
    if kind == "physical":
        reply = qmi_physical_reply(txn, raw)
        summary = radio_summary("card", reply)
    elif kind == "enable":
        reply = qmi_online_reply(txn, raw)
        summary = {"result": "ok"} if reply["ok"] else {"result": "qmi_error", "error": reply["error"]}
    else:
        reply = qmi_reply(kind, txn, raw)
        extra = qmi_details(kind, txn, raw)
        if kind == "mode" and reply["ok"]:
            fields = qmi_fields(kind, txn, raw)
            if 0x10 in fields and any(fields[0x10]):
                extra["reason_bits_set"] = True
        summary = {**radio_summary(kind, reply), **extra}
        reply.update(extra)
    return reply, summary


class PrTrial(RadioTrial):
    def __init__(self, handles, started, service):
        super().__init__(handles, started)
        self.service = service
        self.blocked = self.enabled_once = False
        self.mode = "unknown"
        self.last_summary = None
        self.next_summary = self.next_check = 0

    def summary(self, final=False):
        now = self.elapsed()
        counts = self.service.summary()
        if final or (now >= self.next_summary and counts != self.last_summary):
            emit(phase="pr_final" if final else "pr", ms=round(now * 1000), **counts)
            self.last_summary = counts
            self.next_summary = now + 2

    def pump(self):
        if self.elapsed() >= self.next_check:
            self.check()
            self.next_check = self.elapsed() + 0.10
        for token in self.service.expire(time.monotonic()):
            pr_send(token, b"")
        req = pr_receive()
        if req is not None:
            for response in self.service.handle(req[0], req[1:], time.monotonic()):
                pr_send(req[0], response)
        self.summary()
        return req is not None

    def pause(self, seconds):
        until = self.elapsed() + seconds
        while self.elapsed() < until:
            if not self.pump():
                time.sleep(0.002 if self.service.summary()["active"] or not self.ready else 0.015)

    def wait_for_link(self):
        since = found = None
        while self.elapsed() < 75:
            good, complete = self.check()
            now = self.elapsed()
            if good:
                if since is None:
                    since = now
                if now - since >= 2 and not self.mission:
                    self.mission = True
                    emit(phase="mission", ms=round(now * 1000), stable_ms=round((now - since) * 1000),
                         **self.previous, **supply())
                if complete:
                    if found is None:
                        found = now
                    if self.mission and now - found >= 1:
                        self.ready = True
                        ensure(self.last_link["sent"] == 0, "prior_query")
                        return
                else:
                    found = None
                ensure(now - since < 56, "services_timeout")
            else:
                ensure(since is None, "mission_lost")
            self.pause(0.05)
        raise TrialStop("startup_timeout")

    def query(self, kind):
        ensure(self.mission and self.ready and self.txn < 24, "query_gate")
        self.check()
        ensure(self.last_link["sent"] == self.txn, "external_query")
        if kind in ("enable", "scan"):
            ensure(not self.blocked and self.empty_samples >= 2 and not self.search_sent, "radio_gate")
            if kind == "enable":
                ensure(not self.enabled_once and self.mode in ("offline", "low_power"), "enable_gate")
                self.enabled_once = True
                self.empty_samples = 0
                self.online = False
            else:
                ensure(self.online and self.mode == "online", "scan_gate")
                self.search_sent = True
        self.txn += 1
        payload = pr_request(kind, self.txn)
        started = self.elapsed()
        end = min(PR_LIMIT - 1, started + (300 if kind == "scan" else 8 if kind == "enable" else 3))
        next_report = started + 10
        radio_write(payload.hex().encode("ascii") + b"\n")
        try:
            while self.elapsed() < end:
                self.check()
                ensure(self.last_link["sent"] == self.txn, "query_sequence")
                raw = radio_read()
                if raw is not None:
                    try:
                        reply, summary = pr_decoded(kind, self.txn, raw)
                    except ValueError:
                        emit(phase=kind, result="invalid", txn=self.txn)
                        raise TrialStop("qmi_format") from None
                    emit(phase=kind, txn=self.txn, ms=round(self.elapsed() * 1000),
                         **summary, **supply())
                    return reply
                if self.elapsed() >= next_report:
                    emit(phase="waiting", kind=kind, seconds=int(self.elapsed() - started), **supply())
                    next_report += 10
                self.pause(0.2 if kind == "scan" else 0.05)
            emit(phase=kind, result="timeout", txn=self.txn, ms=round(self.elapsed() * 1000))
            return {}
        finally:
            radio_write(b"drop\n")

    def inspect_slots(self):
        cards = self.query("card").get("slots", [])
        ensure(not any(x in ("present", "ready", "initializing", "locked") for x in cards),
               "unexpected_sim")
        physical = self.query("physical").get("slots", [])
        ensure("present" not in physical, "unexpected_sim")
        state = self.query("mode")
        self.mode = state.get("mode", "unknown")
        self.blocked |= bool(state.get("hardware_restricted") or state.get("reason_bits_set"))
        self.online = self.mode == "online"
        confirmed = cards == physical == ["absent", "absent"]
        normal = self.mode in ("online", "offline", "low_power")
        self.empty_samples = self.empty_samples + 1 if confirmed and normal else 0

    def reception(self):
        service = self.query("serving")
        ensure(service.get("registration") != "registered", "unexpected_registration")
        modern = self.query("signal")
        legacy = self.query("strength")
        return bool(modern.get("dbm") or legacy.get("dbm"))

    def run(self):
        try:
            self.wait_for_link()
            # At most five complete observations: ten UIM transactions.
            # A successful request to enable the radio never counts as an
            # online reading. Require two new observations afterwards.
            for delay in (0, 2, 5):
                self.pause(delay)
                self.inspect_slots()
                if self.empty_samples >= 2 or self.blocked:
                    break
            reception = self.reception()
            if self.empty_samples >= 2 and not self.blocked and not self.online:
                if not self.query("enable").get("ok"):
                    self.blocked = True
            for delay in (2, 4):
                self.pause(delay)
                self.inspect_slots()
            if self.empty_samples >= 2 and self.online and not self.blocked:
                service = self.query("serving")
                ensure(service.get("registration") != "registered", "unexpected_registration")
                self.query("scan")
            else:
                reason = ("restricted" if self.blocked else
                          "unconfirmed_empty" if self.empty_samples < 2 else "not_online")
                emit(phase="skipped", kind="scan", reason=reason)
            self.pause(1)
            reception = self.reception() or reception
            self.check()
            emit(phase="finished", sent=self.txn, answers=self.last_link["answers"],
                 empty_confirmed=self.empty_samples >= 2, received_power=reception,
                 enable_sent=self.enabled_once, scan_sent=self.search_sent, **supply())
        finally:
            self.summary(final=True)
