"""Two supervised LTE measurements for the Denial status bar on one RAM boot."""

STATUS_RUN = "/run"
STATUS_DIR = "alioth-x55-status"
STATUS_OWNER = (0, 0)
STATUS_STATES = ("searching", "not_registered")
STATUS_THRESHOLDS = (-115, -105, -95, -85)
ALLOW_STATUS_WAKE = False


@contextmanager
def status_fd(parent, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def status_permissions(fd, mode):
    # The trial sets umask 077. Change only the public status objects.
    os.fchown(fd, *STATUS_OWNER)
    os.fchmod(fd, mode)
    info = os.fstat(fd)
    ensure((info.st_uid, info.st_gid) == STATUS_OWNER and stat.S_IMODE(info.st_mode) == mode,
           "status_permissions")


@contextmanager
def status_channel(counts):
    flags = os.O_RDONLY | os.O_DIRECTORY
    with status_fd(None, STATUS_RUN, flags) as run:
        parent = os.fstat(run)
        ensure(parent.st_uid == STATUS_OWNER[0] and not parent.st_mode & 0o022, "status_parent")
        os.mkdir(STATUS_DIR, 0o700, dir_fd=run)
        try:
            with status_fd(run, STATUS_DIR, flags) as area:
                status_permissions(area, 0o755)
                try:
                    if ALLOW_STATUS_WAKE is True:
                        with status_fd(area, "wake", os.O_WRONLY | os.O_CREAT | os.O_EXCL) as fd:
                            status_permissions(fd, 0o644)
                    yield run, area
                finally:
                    for name in ("reading", "wake", ".new"):
                        try:
                            os.unlink(name, dir_fd=area)
                        except FileNotFoundError:
                            pass
        finally:
            os.rmdir(STATUS_DIR, dir_fd=run)
            emit(phase="status", cleared=True, **counts)


def status_publish(area, seq, stamp, registration, rsrp):
    ensure(type(seq) is int and seq in (1, 2) and type(stamp) is int and
           0 <= stamp < 10**13 and stamp % 10 == 0 and
           type(registration) is str and registration in STATUS_STATES and
           type(rsrp) is int and -140 <= rsrp <= -44, "status_fields")
    line = f"X55v1 {seq} {stamp} no-sim {registration} lte {rsrp}\n".encode("ascii")
    with status_fd(area, ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL) as fd:
        ensure(os.write(fd, line) == len(line), "status_write")
        status_permissions(fd, 0o644)
    os.replace(".new", "reading", src_dir_fd=area, dst_dir_fd=area)


def status_drawn(run, seq, stamp, rsrp):
    # Untrusted UI hint only. O_PATH never opens data or lists a directory.
    level = sum(rsrp >= limit for limit in STATUS_THRESHOLDS)
    name = f"alioth-x55-drawn-{seq}-{stamp}-{level}"
    flags = os.O_PATH | os.O_DIRECTORY
    try:
        with status_fd(run, "user", flags) as users, status_fd(users, "1000", flags) as user:
            with status_fd(user, name, flags):
                return True
    except OSError:
        return False


class StatusTrial(PowerTrial):
    def query(self, kind):
        ensure(kind != "scan", "status_no_scan")
        reply = super().query(kind)
        self.last_serving = reply if kind == "serving" else {}
        return reply

    def measure(self, seq):
        # Each measurement follows a new, unregistered NAS serving reply.
        serving = self.last_serving
        registration = serving.get("registration")
        if (self.blocked or not self.online or self.mode != "online" or self.empty_samples != 2
                or not self.unregistered or not serving.get("ok") or registration not in STATUS_STATES
                or "lte" not in serving.get("radios", ())):
            return None
        signal = self.query("signal")
        rsrp = signal.get("dbm", {}).get("lte_rsrp")
        if self.blocked or not signal.get("ok") or type(rsrp) is not int or not -140 <= rsrp <= -44:
            return None
        stamp = time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 10_000_000 * 10
        if seq == 2:
            # Never substitute RSSI for RSRP. Require the independent standard
            # query to complete before exposing the second reading.
            strength = self.query("strength")
            if (self.blocked or not strength.get("ok") or
                    not {"lte_rssi", "lte_rsrp"}.intersection(strength.get("dbm", {}))):
                return None
        self.check()
        return stamp, registration, rsrp

    def run(self):
        counts = {"published": 0, "drawn": 0}
        try:
            with status_channel(counts) as (run, area):
                mode = self.confirm_online()
                if mode == "online" and not self.blocked:
                    for seq in (1, 2):
                        if seq == 2:
                            self.registration()
                        sample = self.measure(seq)
                        if sample is None:
                            break
                        stamp, registration, rsrp = sample
                        status_publish(area, seq, stamp, registration, rsrp)
                        counts["published"] += 1
                        self.pause(8)
                        counts["drawn"] += int(status_drawn(run, seq, stamp, rsrp))
            self.check()
            emit(phase="finished", sent=self.txn, answers=self.last_link["answers"],
                 empty_confirmed=self.empty_samples == 2, received_power=bool(counts["published"]),
                 lower_sent=self.lower_sent, enable_sent=self.enabled_once,
                 scan_sent=self.search_sent, **supply())
        finally:
            self.authorized = None
            self.summary(final=True)
