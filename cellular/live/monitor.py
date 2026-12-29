"""Isolated X55M QMI monitor, appended to the pinned status trial library."""


def live_link():
    # The monitor uses the existing link_status ABI, but the driver reports
    # cumulative u32 counters across many 16-bit QMI transaction cycles.
    text = status(RADIO_DRIVER / "link_status")
    if text == "idle\n":
        return {}
    ensure(not text.startswith("failed "), "ipcr_failed")
    fields = RADIO_LINK.fullmatch(text)
    ensure(fields and all(len(part) <= 10 for part in fields.groups()), "ipcr_status")
    hello, total, services, target, sent, answers, ignored = map(int, fields.groups())
    ensure(target in (-errno.EADDRNOTAVAIL, 0, 1) and answers <= sent and
           max(hello, total, sent, ignored) < 2**32, "ipcr_counters")
    return dict(services=services, target=target, announcements=total, sent=sent, answers=answers)


class _LiveMonitor(StatusTrial):
    READS = ("card", "physical", "mode", "serving", "signal")

    def __init__(self, handles, guard, ready):
        # The caller owns the file service, environmental checks and cleanup.
        super().__init__(handles, time.monotonic(), None)
        self.guard, self.on_amss = guard, ready
        self.last_serving = {}
        self.step = None

    def inhibit(self, reason):
        # The historical trial could continue collecting diagnostics after
        # an invalid observation. A live service must stop at that observation.
        super().inhibit(reason)
        raise TrialStop(reason)

    def check(self, pending=False):
        drain(*self.handles, self.ctrl, self.phases, self.opened)
        state = radio_sample(self.ctrl)
        ensure(state["driver"] != "failed" and not state["cached"].endswith("_error"),
               "controller_failed")
        ensure(state["error"] == "none", "sahara_failed")
        good = ready_amss(state, self.opened) and self.phases == ["sbl", "amss"]
        ensure(good or not self.mission, "mission_lost")
        link = live_link()
        if link:
            ensure(link["sent"] == self.txn and link["answers"] >= self.txn - int(pending),
                   "query_sequence")
        complete = (state["ipcr_bound"] and link.get("services") == 7 and
                    link["target"] == 1 and link["announcements"] >= 3)
        ensure(complete or not self.ready, "control_lost")
        self.next_check = time.monotonic() + 0.25
        return good, complete

    def pause(self, seconds):
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            active = self.guard()
            if time.monotonic() >= self.next_check:
                self.check()
            left = until - time.monotonic()
            if left > 0:
                time.sleep(min(left, 0.002 if active else 0.1 if self.ready else 0.005))

    def wait_for_link(self):
        since = found = None
        while self.elapsed() < 75:
            self.guard()
            good, complete = self.check()
            now = self.elapsed()
            if good:
                if since is None:
                    since = now
                if now - since >= 2 and not self.mission:
                    self.mission = True
                    self.on_amss()
                if complete:
                    if found is None:
                        found = now
                    if self.mission and now - found >= 1:
                        self.ready = True
                        return
                else:
                    found = None
                ensure(now - since < 56, "services_timeout")
            else:
                ensure(since is None, "mission_lost")
            self.pause(0.05)
        raise TrialStop("startup_timeout")

    def _authorize(self, kind):
        decision, self.authorized = self.authorized, None
        ensure(self.ready and self.mission and not self.blocked and
               self.txn < 2**32 - 1 and (self.step is not None or self.txn < 24), "query_gate")
        if self.step is not None:
            ensure(kind == self.READS[self.step], "monitor_order")
        if kind in ("lower", "enable", "signal"):
            required = 2 if self.step is None else 1
            ensure(self.unregistered and self.empty_samples == required and
                   self.last_serving.get("registration") in STATUS_STATES, "serving_gate")
            if kind == "signal":
                ensure(self.online and self.mode == "online", "online_gate")
            else:
                ensure(self.step is None and kind == decision and not self.enabled_once,
                       "power_gate")
                if kind == "lower":
                    ensure(not self.lower_sent and self.mode == "shutting_down", "lower_gate")
                    self.lower_sent = True
                else:
                    ensure(self.mode == "low_power" or
                           (self.mode == "offline" and not self.lower_sent), "enable_gate")
                    self.enabled_once = True
                self.online = False
            self.unregistered = False
            self.empty_samples = 0
        else:
            ensure(kind in self.READS, "query_kind")
        self.last_serving = {}

    def _exchange(self, kind):
        self.guard()
        if hasattr(self.guard, "before_command"):
            self.guard.before_command(kind, self.step)
        self.check()
        wire_id = self.txn % 65535 + 1
        request = pr_request(kind, wire_id)
        deadline = time.clock_gettime(time.CLOCK_BOOTTIME) + (8 if kind in ("enable", "lower") else 3)
        self.txn += 1
        radio_write(request.hex().encode("ascii") + b"\n")
        try:
            while True:
                active = self.guard()
                if time.monotonic() >= self.next_check:
                    self.check(pending=True)
                ensure(time.clock_gettime(time.CLOCK_BOOTTIME) < deadline, "qmi_timeout")
                raw = radio_read()
                if raw is not None:
                    self.check()
                    ensure(time.clock_gettime(time.CLOCK_BOOTTIME) < deadline, "qmi_timeout")
                    try:
                        reply, _ = pr_decoded(kind, wire_id, raw)
                    except ValueError:
                        raise TrialStop("qmi_format") from None
                    ensure(reply.get("ok"), "qmi_error")
                    return reply
                time.sleep(0.002 if active else 0.02)
        finally:
            radio_write(b"drop\n")

    def query(self, kind):
        self._authorize(kind)
        reply = self._exchange(kind)
        if kind == "card":
            ensure(reply.get("compatible"), "logical_slots")
        elif kind == "physical":
            ensure(reply.get("slots") == ["absent", "absent"], "physical_slots")
        elif kind == "mode":
            ensure(not reply.get("hardware_restricted") and not reply.get("reason_bits_set"),
                   "restricted")
            if self.step is not None:
                ensure(reply.get("mode") == "online", "mode_lost")
        elif kind == "serving":
            ensure(reply.get("registration") in STATUS_STATES, "unexpected_registration")
            self.last_serving = reply
        if kind == "signal":
            self.step = 0
        elif self.step is not None:
            self.step += 1
        return reply

    def run(self, publish, withdraw):
        # Inherited confirmation retains the exact 5 -> 1 -> 0 handling,
        # 62-second settle and two new complete observations five seconds apart.
        ensure(self.confirm_online() == "online" and not self.blocked, "online_unconfirmed")
        while True:
            serving = self.last_serving
            rsrp = self.query("signal").get("dbm", {}).get("lte_rsrp")
            if "lte" in serving.get("radios", ()) and type(rsrp) is int and -140 <= rsrp <= -44:
                publish(serving["registration"], rsrp)
            else:
                withdraw()
            self.pause(5)
            self.inspect_slots()
            self.registration()


def live_monitor(handles, guard, publish, withdraw, ready):
    """Block until a fault or a caller exception. Never restart a radio operation."""
    withdraw()
    try:
        _LiveMonitor(handles, guard, ready).run(publish, withdraw)
    finally:
        withdraw()
