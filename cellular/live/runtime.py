"""Power4 X55M service. Executed only from the installed, verified root-owned tree."""


def module_dir():
    ensure(type(PILOT) is bool, "service_mode")
    return LIVE_PILOT if PILOT else LIVE_INSTALL


def verify_modules():
    base = module_dir()
    safe_directory(base)
    for name, sha in LIVE_MODULES.items():
        path = base / name
        st = path.lstat()
        ensure(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1 and
               stat.S_IMODE(st.st_mode) == 0o400 and 0 < st.st_size < 512 * 1024 and
               hashlib.sha256(path.read_bytes()).hexdigest() == sha, "module_digest")


def system_shape():
    handset(trial=False)
    recovery()
    no_fallback()
    verify_modules()
    ensure(missing(Path(os.fsdecode(KUPFER)) / FW_SUB) and search_path() in (KUPFER, KUPFER + b"\n"),
           "firmware_policy")
    ensure(not any(arg.startswith(("alioth_x55", "alioth_sahara.", "alioth_ipcr."))
                   for arg in Path("/proc/cmdline").read_text().split()), "module_override")
    ensure(missing(LIVE_PIN) and missing(LIVE_FS) and missing(Path(STATUS_RUN) / STATUS_DIR)
           and missing(Path("/run/alioth-x55-used")) and missing(Path("/run/alioth-x55-status"))
           and missing(Path("/sys/module/alioth_ipcr")) and missing(RADIO_DRIVER)
           and missing(Path("/sys/module/alioth_x55_board")) and missing(PCI_DRIVER)
           and missing(SAHARA_DRIVER), "prior_session")
    ensure(Path("/proc/self/ns/mnt").samefile("/proc/1/ns/mnt"), "private_mounts")
    ensure(Path("/sys/power/resume").read_text().strip() == "0:0", "disk_resume")
    available, = (int(s.split()[1]) for s in Path("/proc/meminfo").read_text().splitlines()
                  if s.startswith("MemAvailable:"))
    ensure(available > 768 * 1024, "free_memory")
    ensure(not tuple(SLOT.parent.glob("0002:*")), "domain_present")
    gic = DT / "soc@0/interrupt-controller@17a00000"
    phy = DT / "soc@0/phy@1c16000"
    ensure((phy / "status").read_bytes() == b"disabled\0" and
           (RC / "linux,pci-domain").read_bytes() == bytes([0, 0, 0, 2]) and
           missing(RC / "pcie@0/wwan@0") and missing(DT / "aliases/alioth-modem") and
           all(missing(gic / p) for p in ("msi-controller", "mbi-ranges", "mbi-alias")) and
           all(missing(RC / p) for p in ("msi-map", "msi-parent")), "daily_layout")
    safe_directory(Path("/run"))
    ensure(any(s.split()[1:3] == ["/run", "tmpfs"]
               for s in Path("/proc/self/mounts").read_text().splitlines()), "runtime_root")
    operating_supply()


def attached_board():
    ensure(POWER4_ID in Path("/sys/kernel/notes").read_bytes() and
           kernel_args("androidboot.slot_suffix") == ["_b"] and
           missing(DT / "chosen/denial,x55-boot") and
           (RC / "status").read_bytes() == b"okay\0" and
           status(BOARD_PARAMS / "phase") == "5\n" and status(BOARD_PARAMS / "fault") == "0\n" and
           status(BOARD_PARAMS / "vectors") == "0\n", "board_gate")
    port = RC / "pcie@0"
    node = port / "wwan@0"
    root = SLOT.parent / "0002:00:00.0"
    ensure(set(SLOT.parent.glob("0002:*")) == {root, SLOT} and
           (port / "aspm-no-l0s").read_bytes() == b"" and (node / "qcom,flashless").read_bytes() == b""
           and (node / "denial,x55-live").read_bytes() == b"" and (node / "status").read_bytes() == b"okay\0"
           and (node / "compatible").read_bytes() == b"pci17cb,0306\0"
           and (DT / "aliases/alioth-modem").read_bytes() == b"/soc@0/pcie@1c10000/pcie@0/wwan@0\0"
           and (node / "reg").read_bytes() == (0x10000).to_bytes(4, "big") + bytes(16)
           and (root / "of_node").samefile(port) and (SLOT / "of_node").samefile(node), "endpoint_tree")
    ensure([(SLOT / name).read_text().strip() for name in
            ("vendor", "device", "subsystem_vendor", "subsystem_device")] ==
           ["0x17cb", "0x0306", "0x17cb", "0x010c"] and missing(SLOT / "driver") and
           (SLOT / "driver_override").read_text().strip() == "alioth-x55-pci" and
           (SLOT / "iommu_group/type").read_text().strip() == "DMA" and
           int((SLOT / "current_link_width").read_text()) in (1, 2), "pci_slot")
    check_pci_owner()


def store_exclusive(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o400)
    with os.fdopen(fd, "wb", buffering=0) as out:
        ensure(out.write(data) == len(data), "short_record")
        os.fsync(out.fileno())


def remove_pin():
    if not missing(LIVE_PIN):
        safe_directory(LIVE_PIN.parent)
        st = LIVE_PIN.lstat()
        ensure(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and st.st_nlink == 1 and
               LIVE_PIN.read_bytes() == LIVE_BLACKLIST, "pin_changed")
        LIVE_PIN.unlink()
    if (LIVE_FS / "modprobe_created").is_file():
        try:
            LIVE_PIN.parent.rmdir()
        except OSError as ex:
            if ex.errno not in (errno.ENOTEMPTY, errno.ENOENT):
                raise
        (LIVE_FS / "modprobe_created").unlink()


def attach(guard):
    if missing(LIVE_PIN.parent):
        LIVE_PIN.parent.mkdir(mode=0o755)
        LIVE_PIN.parent.chmod(0o755)
        store_exclusive(LIVE_FS / "modprobe_created", b"1")
    safe_directory(LIVE_PIN.parent)
    store_exclusive(LIVE_PIN, LIVE_BLACKLIST)
    try:
        guard.check(force=True)
        checked_run("/usr/bin/insmod", module_dir() / "alioth_x55_board.ko", "enable=1", timeout=14)
        deadline = live_clock() + 15
        while live_clock() < deadline:
            ensure(status(BOARD_PARAMS / "fault") == "0\n", "board_fault")
            if status(BOARD_PARAMS / "phase") == "5\n" and SLOT.is_dir():
                time.sleep(0.5)
                attached_board()
                guard.check(force=True)
                if not missing(LIVE_MANAGER):
                    event("generic_idle")
                event("pcie")
                return
            guard.check()
            time.sleep(0.10)
        raise TrialStop("pcie_timeout")
    finally:
        remove_pin()


def disown_modules():
    # Never remove the MHI core (also used by other hardware), the board,
    # or anything that was present before we acquired this per-boot lease.
    for name in ("alioth_x55_pci", "alioth_ipcr", "alioth_sahara"):
        loaded = Path("/sys/module") / name
        if not missing(loaded):
            ensure((LIVE_FS / name).is_file(), "module_owner")
            checked_run("/usr/bin/rmmod", name, timeout=40)
            ensure(missing(loaded), "unload_failed")
    if not missing(BOARD_PARAMS):
        ensure(status(BOARD_PARAMS / "vectors") == "0\n", "interrupt_cleanup")
    ensure(missing(SLOT / "driver"), "still_bound")


def take_module(name, *args):
    ensure(name + ".ko" in LIVE_MODULES and name != "alioth_x55_board" and
           missing(Path("/sys/module") / name), "module_already_present")
    store_exclusive(LIVE_FS / name, b"1")
    checked_run("/usr/bin/insmod", module_dir() / (name + ".ko"), *args, timeout=22)


class Reading:
    def __init__(self, directory):
        self.directory = directory
        self.sequence = self.stamp = self.max_gap_ms = 0
        self.valid = False

    def clear(self):
        for name in ("reading", ".new"):
            try:
                os.unlink(name, dir_fd=self.directory)
            except FileNotFoundError:
                pass
        self.valid = False

    def update(self, registration, rsrp):
        stamp = time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 10_000_000 * 10
        ensure(type(registration) is str and registration in STATUS_STATES and
               type(rsrp) is int and -140 <= rsrp <= -44 and self.sequence < 2147483647 and
               self.stamp < stamp < 10**16, "reading")
        if PILOT and self.sequence:
            self.max_gap_ms = max(self.max_gap_ms, stamp - self.stamp)
        self.sequence += 1
        self.stamp = stamp
        data = f"X55v2 {self.sequence} {stamp} no-sim {registration} lte {rsrp}\n".encode("ascii")
        with status_fd(self.directory, ".new", os.O_WRONLY | os.O_CREAT | os.O_EXCL) as fd:
            ensure(os.write(fd, data) == len(data), "reading_write")
            status_permissions(fd, 0o644)
        os.replace(".new", "reading", src_dir_fd=self.directory, dst_dir_fd=self.directory)
        self.valid = True
        if self.sequence == 1:
            event("first_signal", **({"rsrp": rsrp} if PILOT else {}))
        elif PILOT and self.sequence % 12 == 0:
            event("progress", readings=self.sequence)

    def verify_pilot(self):
        # An early burst followed by stale bars cannot pass a live test.
        # Count the final interval only until sampling stopped, before teardown.
        ensure(PILOT and self.sequence >= 24, "insufficient_readings")
        age = time.clock_gettime_ns(time.CLOCK_BOOTTIME) // 1_000_000 - self.stamp
        gap = max(age, self.max_gap_ms)
        event("longest_gap", milliseconds=gap)
        ensure(age >= 0 and gap < 12000, "stale_pilot")


def observe(guard, reading, handles, path):
    def ready():
        ensure(status(BOARD_PARAMS / "vectors") == "4\n", "interrupt_count")
        path.close()
        ensure(search_path() == original_path(), "path_restore")
        event("amss")

    def publish(registration, rsrp):
        guard.check()
        reading.update(registration, rsrp)
        if guard.measured is None:
            guard.measured = live_clock()

    guard.check(force=True)
    attached_board()
    ensure(search_path() == bytes(FW_ROOT), "search_missing")
    take_module("alioth_x55_pci", "alioth_sdx55m=1")
    try:
        live_monitor(handles, guard, publish, reading.clear, ready)
    except NormalStop as reason:
        if PILOT and reason.args == ("pilot_complete",):
            reading.verify_pilot()
        raise


def bring_up(guard, reading):
    attach(guard)
    verify_modules()
    core_module()
    ram_protect()
    with pr_prepare() as tree, ram_storage() as directory:
        stage_files(directory)
        seal_ram()
        attached_board()
        guard.check(force=True)
        ensure(search_path() == original_path(), "path_initial")
        event("sealed")
        try:
            take_module("alioth_sahara")
            take_module("alioth_ipcr")
            initial = parse_client(status(SAHARA_DRIVER / "boot_status"))
            ensure(initial["sbl"] == initial["amss"] == 0 and not initial["requested"]
                   and initial["error"] == "none" and not initial["unknown"], "sahara_busy")
            ensure(live_link() == {}, "ipcr_busy")
            pr_endpoint()
            ensure(pr_receive() is None, "stale_request")
            with watch(directory) as handles, ram_managed(*tree) as service, ExitStack() as path:
                guard.service = service
                path.enter_context(search_ram())
                try:
                    observe(guard, reading, handles, path)
                finally:
                    guard.service = None
        finally:
            disown_modules()


def sync_directory(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def original_path():
    return KUPFER + (b"\n" if (LIVE_FS / "newline").is_file() else b"")


def acquire():
    # A persistent marker must reach disk before the first hardware change.
    # An unclean stop leaves it behind and skips the next normal startup.
    LIVE_FS.mkdir(mode=0o700)
    store_exclusive(LIVE_FS / "mode", b"pilot" if PILOT else b"daily")
    prior = search_path()
    ensure(prior in (KUPFER, KUPFER + b"\n"), "prior_search")
    if prior != KUPFER:
        store_exclusive(LIVE_FS / "newline", b"1")
    if not PILOT:
        safe_directory(LIVE_LATCH)
        store_exclusive(LIVE_LATCH / "pending", b"v1\n")
        sync_directory(LIVE_LATCH)
    store_exclusive(LIVE_FS / "owned", b"1")


def release():
    ensure(missing(FW_ROOT) and missing(LIVE_PIN) and search_path() == original_path() and
           missing(Path(STATUS_RUN) / STATUS_DIR) and missing(SLOT / "driver") and
           all(missing(Path("/sys/module") / name) for name in
               ("alioth_x55_pci", "alioth_ipcr", "alioth_sahara")), "incomplete_cleanup")
    if not PILOT:
        safe_directory(LIVE_LATCH)
        ensure((LIVE_LATCH / "pending").read_bytes() == b"v1\n", "latch_changed")
        (LIVE_LATCH / "pending").unlink()
        sync_directory(LIVE_LATCH)
    store_exclusive(LIVE_FS / "completed", b"1")
    event("clean")


def reap_failed():
    """ExecStopPost for a killed service. Never clear the failure latch."""
    if missing(LIVE_FS):
        return
    safe_directory(LIVE_FS)
    if missing(LIVE_FS / "owned") or not missing(LIVE_FS / "completed"):
        return
    ensure((LIVE_FS / "mode").read_bytes() == (b"pilot" if PILOT else b"daily"), "lease")
    visible = Path(STATUS_RUN) / STATUS_DIR
    if not missing(visible):
        safe_directory(visible)
        for name in ("reading", ".new"):
            (visible / name).unlink(missing_ok=True)
        visible.rmdir()
    try:
        if search_path() == bytes(FW_ROOT):
            SEARCH.write_bytes(original_path())
            ensure(search_path() == original_path(), "path_recovery")
        disown_modules()
    finally:
        remove_pin()
        if not missing(FW_ROOT):
            safe_directory(FW_ROOT)
            if os.path.ismount(FW_ROOT):
                ram_check("ro" in next(line.split()[3].split(",") for line in
                          Path("/proc/self/mounts").read_text().splitlines()
                          if line.split()[1] == str(FW_ROOT)))
                checked_run("/usr/bin/umount", "-in", FW_ROOT)
            FW_ROOT.rmdir()
    event("emergency_cleanup")


def wait_for_desktop(switches):
    stop = live_clock() + (3 if PILOT else 120)
    flight = FlightState()
    while live_clock() < stop:
        if STOPPING:
            raise NormalStop("stop")
        try:
            if flight.read():
                raise NormalStop("flight")
        except FileNotFoundError:
            time.sleep(0.5)
            continue
        if switches.owner(switches.LOGIN) and switches.owner(switches.NM):
            switches.check()
            if not wwan_allowed():
                raise NormalStop("rfkill")
            return
        time.sleep(0.5)
    raise NormalStop("session_absent")


def run_live():
    if not PILOT:
        safe_directory(LIVE_LATCH)
        if not missing(LIVE_LATCH / "pending"):
            event("previous_failure")
            return
    if not missing(LIVE_FS):
        event("already_attempted")
        return
    handset(trial=False)
    with closing(SystemSwitches()) as switches:
        wait_for_desktop(switches)
        system_shape()
        event("verified", pilot=int(PILOT))
        acquire()
        try:
            with status_channel({}) as (_, directory):
                reading = Reading(directory)
                guard = LiveGuard(switches, reading.clear)
                try:
                    guard.check(force=True)
                    bring_up(guard, reading)
                    raise TrialStop("monitor_returned")
                finally:
                    reading.clear()
                    event("withdrawn", readings=reading.sequence)
        except NormalStop as reason:
            event(reason.args[0])
            release()


def live_entry():
    global PILOT
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    ensure(len(sys.argv) == 2 and sys.argv[1] in ("run", "check", "reap"), "command")
    path = Path(__file__)
    ensure(path in (LIVE_INSTALL / "service.py", LIVE_PILOT / "service.py") and
           path.resolve(strict=True) == path and sys.flags.isolated and sys.flags.dont_write_bytecode
           and os.getresuid() == (0, 0, 0), "service_path")
    PILOT = path.parent == LIVE_PILOT
    signal.signal(signal.SIGTERM, stop_requested)
    signal.signal(signal.SIGINT, stop_requested)
    try:
        if sys.argv[1] == "reap":
            reap_failed()
        elif sys.argv[1] == "check":
            with closing(SystemSwitches()) as switches:
                wait_for_desktop(switches)
                system_shape()
                event("preflight")
        else:
            run_live()
    except NormalStop as reason:
        event(reason.args[0])
        return int(sys.argv[1] == "check" or PILOT)
    except TrialStop as exc:
        reason = exc.args[0] if exc.args else ""
        if type(reason) is not str or not re.fullmatch("[a-z_]{1,32}", reason):
            reason = "rejected"
        event("failed_" + reason)
        return 1
    except BaseException as exc:
        # Keep raw paths, command output, settings and file contents private.
        event("runtime_error", error=exc.errno if type(getattr(exc, "errno", None)) is int else 0)
        return 1
    return 0
