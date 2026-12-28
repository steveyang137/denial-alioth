"""One supervised, standard temporary-low-power transition on the X55M.

These hooks are concatenated after the flow profile. Keep the old transport,
file service, redaction and supervision. Only the two fixed 0x002e mode
values are accepted by the corresponding IPCR driver.
"""

_flow_request, _flow_decoded = pr_request, pr_decoded


def pr_request(kind, txn):
    if kind != "lower":
        return _flow_request(kind, txn)
    # Normal temporary RF low power (1), distinct from persistent low power (6).
    qmi_check(type(txn) is int and 1 <= txn <= 65535)
    return b"\x02" + QMI_HEADER.pack(0, txn, 0x002E, 4) + b"\x01\x01\x00\x01"


def pr_decoded(kind, txn, raw):
    # Set Operating Mode uses the same response format for both requests.
    return _flow_decoded("enable" if kind == "lower" else kind, txn, raw)


class PowerTrial(RamTrial):
    def __init__(self, handles, started, service):
        super().__init__(handles, started, service)
        self.lower_sent = False
        self.authorized = None

    def query(self, kind):
        # A second request, including any read, consumes the previous decision.
        decision = self.authorized
        self.authorized = None
        if kind in ("lower", "enable", "scan"):
            ensure(kind == decision and self.unregistered and not self.blocked and
                   self.empty_samples == 2 and not self.search_sent, "power_gate")
            self.unregistered = False
            if kind == "lower":
                ensure(self.mode == "shutting_down" and not self.lower_sent and
                       not self.enabled_once, "lower_gate")
                self.lower_sent = True
                self.empty_samples = 0
            elif kind == "enable":
                ensure(not self.lower_sent or self.mode == "low_power", "low_unconfirmed")
        # Use the original wire I/O directly. It also verifies the conditions
        # for enable and scan, and spends each attempt before writing.
        reply = PrTrial.query(self, kind)
        if reply.get("error") in (69, 79, 82, 83, 98, 115):
            self.inhibit("restricted")
        if kind in ("lower", "enable") and not reply.get("ok"):
            self.inhibit(kind + ("_failed" if reply else "_timeout"))
        return reply

    def paired_mode(self, waits, expected):
        self.authorized = None
        self.unregistered = False
        self.empty_samples = 0
        previous = None
        for wait in waits:
            self.pause(wait)
            logical = self.query("card")
            ensure(not any(x in ("present", "ready", "initializing", "locked")
                           for x in logical.get("slots", ())), "unexpected_sim")
            physical = self.query("physical").get("slots", [])
            ensure("present" not in physical, "unexpected_sim")
            mode = self.query("mode")
            self.mode = mode.get("mode", "unknown")
            self.online = self.mode == "online"
            if mode.get("hardware_restricted") or mode.get("reason_bits_set"):
                self.inhibit("restricted")
            if not logical.get("compatible") or physical != ["absent", "absent"]:
                self.inhibit("unconfirmed_empty")
            elif self.mode not in expected or previous is not None and self.mode != previous:
                self.inhibit("mode_unconfirmed")
            else:
                self.empty_samples += 1
            previous = self.mode
        self.registration()
        if not self.blocked and self.unregistered and self.empty_samples == 2:
            return self.mode
        return None

    def run(self):
        try:
            self.wait_for_link()
            initial = ("offline", "low_power", "shutting_down", "online")
            mode = self.paired_mode((max(1, 7 - self.elapsed()), 2), initial)
            if mode == "shutting_down":
                self.authorized = "lower"
                self.query("lower")
                if not self.blocked:
                    mode = self.paired_mode((2, 3), ("low_power",))
            if mode in ("offline", "low_power") and not self.blocked:
                self.authorized = "enable"
                self.query("enable")
            if not self.blocked and (self.enabled_once or mode == "online"):
                # Neither a setting acknowledgement nor online at boot is
                # sufficient. Always obtain another two online observations.
                mode = self.paired_mode((2, 5), ("online",))
            if self.elapsed() >= PR_LIMIT - 315:
                self.inhibit("time_budget")
            if mode == "online" and not self.blocked:
                self.authorized = "scan"
                self.query("scan")
            else:
                emit(phase="skipped", kind="scan", reason=self.stop_reason or "not_online")
            self.pause(1)
            self.registration()
            reception = self.power_readings()
            self.check()
            emit(phase="finished", sent=self.txn, answers=self.last_link["answers"],
                 empty_confirmed=self.empty_samples == 2, received_power=reception,
                 lower_sent=self.lower_sent, enable_sent=self.enabled_once,
                 scan_sent=self.search_sent, **supply())
        finally:
            self.authorized = None
            self.summary(final=True)
