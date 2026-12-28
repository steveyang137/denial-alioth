"""Read only the isolated controller, without exporting QMI or QRTR frames."""
import errno
import os
from pathlib import Path
import re
import stat
import time


RADIO_DRIVER = Path("/sys/bus/mhi/drivers/alioth_ipcr")
RADIO_QUERY = RADIO_DRIVER / "query"
RADIO_LINK = re.compile(r"hello=(\d+) announcements=(\d+) services=([0-7]) target=(-?\d+) "
                        r"sent=(\d+) answers=(\d+) ignored=(\d+)\n")


def radio_status():
    text = status(RADIO_DRIVER / "link_status")
    if text == "idle\n":
        return {}
    if failure := re.fullmatch(r"failed (-\d{1,4})\n", text):
        emit(phase="ipcr_failed", errno=-int(failure[1]))
        raise TrialStop("ipcr_failed")
    fields = RADIO_LINK.fullmatch(text)
    ensure(fields, "ipcr_status")
    hello, total, services, target, sent, answers, ignored = map(int, fields.groups())
    ensure(target in (-errno.EADDRNOTAVAIL, 0, 1) and answers <= sent <= 24, "ipcr_counters")
    return dict(hello=hello, announcements=total, services=services, target=target,
                sent=sent, answers=answers, ignored=ignored)


def radio_sample(ctrl):
    driver = status(PCI_DRIVER / "boot_status").strip()
    cached = status(SLOT / "x55_state").strip()
    ensure(driver in PHASES and cached in STATES and (SLOT / "driver").samefile(PCI_DRIVER),
           "pci_state")
    client = parse_client(status(SAHARA_DRIVER / "boot_status"))
    names = {p.name for p in ctrl.iterdir() if p.name.startswith(ctrl.name + "_")}
    sbl, runtime, ipcr = (ctrl.name + "_" + tag for tag in ("SAHARA", "SAHARA_EFS", "X55_IPCR"))
    ensure(names <= {sbl, runtime, ipcr}, "extra_channels")
    def bound(name, expected):
        path = ctrl / name / "driver"
        if name not in names or not path.is_symlink():
            return False
        ensure(path.samefile(expected), "wrong_driver")
        return True
    return {**client, "driver": driver, "cached": cached,
            "runtime_bound": sbl not in names and bound(runtime, SAHARA_DRIVER),
            "ipcr_bound": bound(ipcr, RADIO_DRIVER)}


def radio_write(payload):
    fd = os.open(RADIO_QUERY, os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        ensure(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and stat.S_IMODE(st.st_mode) == 0o600,
               "query_mode")
        ensure(os.write(fd, payload) == len(payload), "short_query")
    finally:
        os.close(fd)


def radio_read():
    fd = os.open(RADIO_QUERY, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        data = os.read(fd, 4096)
    except BlockingIOError:
        return None
    finally:
        os.close(fd)
    ensure(re.fullmatch(rb"(?:[a-f0-9]{2}){7,2047}\n", data), "reply_encoding")
    return bytes.fromhex(data.decode("ascii"))


def radio_summary(kind, reply):
    # Report only the compact outputs of the fixed decoder. In particular,
    # no network names, ids, location, application ids or bytes from the wire.
    if not reply["ok"]:
        return dict(result="qmi_error", error=reply["error"])
    result = dict(result="ok")
    if kind == "card":
        result["reported"] = len(reply["slots"])
        result.update({"card" + str(i): slot for i, slot in enumerate(reply["slots"])})
    elif kind == "mode":
        result["mode"] = reply["mode"]
    elif kind in ("signal", "strength"):
        result.update(reply["dbm"])
        result["readings"] = len(reply["dbm"])
    else:
        result["radios"] = "_".join(reply["radios"]) or "none"
        if kind == "serving":
            result["registration"] = reply["registration"]
        else:
            result.update(scan_status=reply["scan_status"], count=reply["count"])
    return result


class RadioTrial:
    def __init__(self, handles, started):
        self.handles = handles
        self.started = started
        self.ctrl = controller()
        self.phases = []
        self.opened = set()
        self.previous = self.last_link = None
        self.txn = 0
        self.search_sent = False
        self.mission = False
        self.ready = False
        self.empty_samples = 0
        self.empty_count = None
        self.online = False

    def elapsed(self):
        return time.monotonic() - self.started

    def check(self):
        ensure(self.elapsed() < 405, "trial_timeout")
        power = supply()
        drain(*self.handles, self.ctrl, self.phases, self.opened)
        state = radio_sample(self.ctrl)
        evidence = dict(**state, opened=sorted(self.opened), events=list(self.phases))
        if evidence != self.previous:
            emit(phase="transfer", ms=round(self.elapsed() * 1000), **evidence, **power)
            self.previous = evidence
        ensure(state["driver"] != "failed" and not state["cached"].endswith("_error"),
               "controller_failed")
        ensure(state["error"] == "none", "sahara_failed")
        good = ready_amss(state, self.opened) and self.phases == ["sbl", "amss"]
        ensure(good or not self.mission, "mission_lost")
        link = radio_status()
        if link and link != self.last_link:
            emit(phase="ipcr", ms=round(self.elapsed() * 1000), **link)
            self.last_link = link
        complete = (state["ipcr_bound"] and link.get("services") == 7 and
                    link["target"] == 1 and link["announcements"] >= 3)
        ensure(complete or not self.ready, "control_lost")
        return good, complete

    def wait_for_link(self):
        since = found = None
        while self.elapsed() < 65:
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
                ensure(now - since < 35, "services_timeout")
            else:
                ensure(since is None, "mission_lost")
            time.sleep(0.1)
        raise TrialStop("startup_timeout")

    def pause(self, seconds):
        end = time.monotonic() + seconds
        while (delay := end - time.monotonic()) > 0:
            self.check()
            time.sleep(min(0.25, delay))

    def query(self, kind):
        ensure(self.ready and self.mission and self.txn < 24, "query_gate")
        self.check()
        ensure(self.last_link["sent"] == self.txn, "external_query")
        if kind == "scan":
            ensure(self.empty_samples >= 2 and self.online and not self.search_sent, "scan_gate")
            self.search_sent = True
        self.txn += 1
        payload = bytes([QMI_SERVICES[kind]]) + qmi_request(kind, self.txn)
        started = self.elapsed()
        end = started + (300 if kind == "scan" else 3.0)
        next_report = started + 10
        radio_write(payload.hex().encode("ascii") + b"\n")
        try:
            while self.elapsed() < end:
                self.check()
                ensure(self.last_link["sent"] == self.txn, "query_sequence")
                raw = radio_read()
                if raw is not None:
                    try:
                        reply = qmi_reply(kind, self.txn, raw)
                    except ValueError:
                        emit(phase=kind, result="invalid", txn=self.txn)
                        raise TrialStop("qmi_format") from None
                    emit(phase=kind, txn=self.txn, ms=round(self.elapsed() * 1000),
                         **radio_summary(kind, reply), **supply())
                    return reply
                if self.elapsed() >= next_report:
                    emit(phase="waiting", kind=kind, seconds=int(self.elapsed() - started), **supply())
                    next_report += 10
                time.sleep(0.2 if kind == "scan" else 0.05)
            emit(phase=kind, result="timeout", txn=self.txn, ms=round(self.elapsed() * 1000))
            return {}
        finally:
            radio_write(b"drop\n")

    def card_and_mode(self):
        cards = self.query("card").get("slots", [])
        ensure(not any(x in ("present", "ready", "initializing", "locked") for x in cards),
               "unexpected_sim")
        if cards and all(slot == "absent" for slot in cards):
            self.empty_samples = self.empty_samples + 1 if len(cards) == self.empty_count else 1
            self.empty_count = len(cards)
        else:
            self.empty_count = self.empty_samples = 0
        self.online = self.query("mode").get("mode") == "online"

    def reception(self):
        service = self.query("serving")
        ensure(service.get("registration") != "registered", "unexpected_registration")
        modern = self.query("signal")
        legacy = self.query("strength")
        return bool(modern.get("dbm") or legacy.get("dbm"))

    def run(self):
        self.wait_for_link()
        began = self.elapsed()
        for delay in (0, 1, 3, 6, 9):
            self.pause(delay)
            self.card_and_mode()
            if (self.empty_samples >= 2 and self.online) or self.elapsed() - began >= 24:
                break
        reception = self.reception()
        if self.empty_samples and self.online:
            # Fresh card and radio state immediately before the single scan.
            self.pause(1)
            self.card_and_mode()
        if self.empty_samples >= 2 and self.online:
            self.query("scan")
        else:
            emit(phase="skipped", kind="scan",
                 reason="unconfirmed_empty" if self.empty_samples < 2 else "not_online")
        self.pause(1)
        reception = self.reception() or reception
        self.check()
        emit(phase="finished", sent=self.txn, answers=self.last_link["answers"],
             empty_confirmed=self.empty_samples >= 2, received_power=reception,
             scan_sent=self.search_sent, **supply())
