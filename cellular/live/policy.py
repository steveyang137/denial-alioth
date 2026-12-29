"""Read-only local policy for the daily power4 service. No networking control."""
from contextlib import ExitStack
import signal

LIVE_UID = 1000
LIVE_SETTINGS = Path("/run/user/1000/denial")
LIVE_BATTERY = Path("/sys/class/power_supply/qcom-battery")
LIVE_CHARGER = Path("/sys/class/power_supply/pm8150b-charger")
LIVE_RFKILL = Path("/sys/class/rfkill")
LIVE_MANAGER = Path("/sys/module/mhi_pci_generic")
GENERIC_PCI = Path("/sys/bus/pci/drivers/mhi-pci-generic")
LIVE_FS = Path("/run/alioth-x55-owner")
LIVE_LATCH = Path("/var/lib/alioth-x55-live")
LIVE_INSTALL = Path("/opt/alioth-x55-live-v1")
LIVE_PILOT = Path("/run/alioth-x55-pilot")
LIVE_MODULES = {
    "alioth_x55_board.ko": "f6adaf1e1995281f21db20b97efe5f5626976f0341ce0af07e159841cc217be9",
    "alioth_sahara.ko": "6875ad9130f5aca1ba2e0427ecf26f647e85364e5304e4da5822f198013ecef2",
    "alioth_ipcr.ko": "38e5024069b89e4a8d3e67ac71998100f25f4e3e001eff7aa95e6bc23ead67da",
    "alioth_x55_pci.ko": "f25cbc8d715904be8352c3b8ecaac7ac857366876decb0420df7303a87474b7b",
}
BOARD_PARAMS = Path("/sys/module/alioth_x55_board/parameters")
LIVE_PIN = Path("/run/modprobe.d/alioth-x55-live.conf")
LIVE_BLACKLIST = b"blacklist mhi_pci_generic\n"
PILOT = None
STOPPING = False


def live_clock():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def stop_requested(signum, frame):
    global STOPPING
    STOPPING = True


class NormalStop(Exception):
    """Cooperative stop, distinct from a hardware or transport error."""


def event(name, **counts):
    # Fixed labels and bounded integers only. No QMI payloads or user input.
    ensure(re.fullmatch("[a-z_]{1,40}", name) and
           all(re.fullmatch("[a-z_]{1,32}", k) and type(n) is int and -(2**32) < n < 2**40
               for k, n in counts.items()), "event_format")
    print("X55-LIVE", name, " ".join(f"{k}={v}" for k, v in counts.items()), flush=True)


def emit(**record):
    if record.get("phase") == "ram_clear" and record.get("buffers_zero") is True:
        event("erased")
    if PILOT and record.get("phase") == "probe" and record.get("driver") in PHASES:
        event("controller_" + record["driver"])


def safe_directory(path, uid=0):
    # Do not traverse links from the mobile user's runtime tree as root.
    st = path.lstat()
    ensure(stat.S_ISDIR(st.st_mode) and st.st_uid == uid and not st.st_mode & 0o022 and
           path.resolve(strict=True) == path, "directory")


def operating_supply():
    ensure(type(PILOT) is bool, "mode_unset")
    if PILOT:
        return usb_supply()
    b = LIVE_BATTERY
    charge = int((b / "capacity").read_text())
    temp = int((b / "temp").read_text())
    ensure((b / "present").read_text().strip() == "1" and
           0 <= charge <= 100 and -500 <= temp <= 1000, "battery_state")
    if charge < 20 or not 50 <= temp < 400:
        raise NormalStop("battery")
    plug = (LIVE_CHARGER / "online").read_text().strip()
    ensure(plug in ("0", "1"), "charger_state")
    if plug == "1" and (LIVE_CHARGER / "health").read_text().strip() != "Good":
        raise NormalStop("charger")
    return {"charge": charge, "temp_decic": temp, "usb": plug == "1"}


def airplane_value(document):
    plugins = document.get("plugins") if type(document) is dict else None
    ensure(type(plugins) is dict, "settings_format")
    if "denial.airplane_mode" not in plugins:
        # Denial's initial value, only in a complete running settings document.
        return False
    value = plugins["denial.airplane_mode"]
    ensure(type(value) is str and len(value) <= 4096, "airplane_format")
    state = json.loads(value)
    ensure(type(state) is dict and type(state.get("enabled")) is bool, "airplane_format")
    return state["enabled"]


class FlightState:
    def __init__(self):
        self.key = None
        self.enabled = True

    def read(self):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
        with ExitStack() as stack:
            parent = None
            for path in (LIVE_SETTINGS.parent, LIVE_SETTINGS.name):
                fd = os.open(path, flags | os.O_DIRECTORY, dir_fd=parent)
                stack.callback(os.close, fd)
                st = os.fstat(fd)
                ensure(st.st_uid == LIVE_UID and not st.st_mode & 0o022, "settings_directory")
                parent = fd
            fd = os.open("settings.json", flags, dir_fd=parent)
            stack.callback(os.close, fd)
            st = os.fstat(fd)
            ensure(stat.S_ISREG(st.st_mode) and st.st_uid == LIVE_UID and st.st_nlink == 1
                   and not st.st_mode & 0o022 and 0 < st.st_size <= 1 << 20, "settings_file")
            key = st.st_dev, st.st_ino, st.st_ctime_ns, st.st_size
            if key != self.key:
                raw = os.read(fd, st.st_size + 1)
                ensure(len(raw) == st.st_size and os.fstat(fd).st_ctime_ns == st.st_ctime_ns,
                       "settings_changed")
                self.enabled = airplane_value(json.loads(raw))
                self.key = key
            return self.enabled


def wwan_allowed():
    for radio in LIVE_RFKILL.glob("rfkill*"):
        if (radio / "type").read_text().strip() == "wwan":
            if any((radio / key).read_text().strip() != "0" for key in ("soft", "hard")):
                return False
    return True


def check_pci_owner():
    # Stock udev may have cached the module aliases before our /run rule.
    # A driver registered with no clients is distinct from owning the EP.
    # Before enumeration, no_fallback() still requires a clean start.
    ensure(missing(Path("/sys/module/mhi_net")), "foreign_driver")
    if not missing(BOARD_PARAMS) and status(BOARD_PARAMS / "phase") == "5\n":
        driver = SLOT / "driver"
        ensure((SLOT / "driver_override").read_text() == "alioth-x55-pci\n" and
               (missing(driver) or (driver.is_symlink() and driver.samefile(PCI_DRIVER))),
               "pci_ownership")
    else:
        ensure(missing(LIVE_MANAGER) and missing(GENERIC_PCI), "early_driver")
        return
    if missing(LIVE_MANAGER):
        ensure(missing(GENERIC_PCI), "generic_driver")
        return
    registered = LIVE_MANAGER / "drivers"
    entry = registered / "pci:mhi-pci-generic"
    ensure((LIVE_MANAGER / "initstate").read_text() == "live\n" and
           (LIVE_MANAGER / "refcnt").read_text() == "0\n" and
           not any((LIVE_MANAGER / "holders").iterdir()) and
           list(registered.iterdir()) == [entry] and entry.is_symlink() and
           entry.samefile(GENERIC_PCI) and (GENERIC_PCI / "module").is_symlink() and
           (GENERIC_PCI / "module").samefile(LIVE_MANAGER) and
           all(p.name == "module" or not p.is_symlink() for p in GENERIC_PCI.iterdir()) and
           (LIVE_MANAGER / "refcnt").read_text() == "0\n", "generic_busy")


class SystemSwitches:
    """Use a single sd-bus connection, never modify any system or user setting."""
    NM = b"org.freedesktop.NetworkManager"
    LOGIN = b"org.freedesktop.login1"
    MM = b"org.freedesktop.ModemManager1"

    def __init__(self):
        lib = self.lib = ctypes.CDLL("/usr/lib/libsystemd.so.0")
        ptr, string = ctypes.c_void_p, ctypes.c_char_p
        byptr = ctypes.POINTER(ptr)
        lib.sd_bus_open_system.argtypes = [byptr]
        lib.sd_bus_flush_close_unref.argtypes = [ptr]
        lib.sd_bus_flush_close_unref.restype = ptr
        lib.sd_bus_set_method_call_timeout.argtypes = [ptr, ctypes.c_uint64]
        lib.sd_bus_call_method.argtypes = [ptr, string, string, string, string, ptr, byptr, string]
        lib.sd_bus_message_read_basic.argtypes = [ptr, ctypes.c_char, ptr]
        lib.sd_bus_message_unref.argtypes = [ptr]
        lib.sd_bus_message_unref.restype = ptr
        lib.sd_bus_get_property_trivial.argtypes = [ptr, string, string, string, string, ptr, ctypes.c_char, ptr]
        self.bus = ptr()
        ensure(lib.sd_bus_open_system(ctypes.byref(self.bus)) >= 0, "system_bus")
        if lib.sd_bus_set_method_call_timeout(self.bus, 500_000) < 0:
            self.close()
            raise TrialStop("bus_timeout")

    def close(self):
        if self.bus:
            self.lib.sd_bus_flush_close_unref(self.bus)
            self.bus = None

    def owner(self, name):
        reply = ctypes.c_void_p()
        value = ctypes.c_int()
        try:
            ensure(self.lib.sd_bus_call_method(
                self.bus, b"org.freedesktop.DBus", b"/org/freedesktop/DBus", b"org.freedesktop.DBus",
                b"NameHasOwner", None, ctypes.byref(reply), b"s", ctypes.c_char_p(name)) >= 0,
                "bus_service")
            ensure(self.lib.sd_bus_message_read_basic(reply, b"b", ctypes.byref(value)) == 1,
                   "bus_value")
            return bool(value.value)
        finally:
            if reply:
                self.lib.sd_bus_message_unref(reply)

    def boolean(self, service, path, interface, key):
        value = ctypes.c_int()
        ensure(self.lib.sd_bus_get_property_trivial(self.bus, service, path, interface, key, None,
                                                   b"b", ctypes.byref(value)) >= 0, "switch_read")
        return bool(value.value)

    def check(self):
        ensure(self.owner(self.NM) and self.owner(self.LOGIN) and not self.owner(self.MM),
               "service_ownership")
        if not all(self.boolean(self.NM, b"/org/freedesktop/NetworkManager", self.NM, key)
                   for key in (b"NetworkingEnabled", b"WwanEnabled", b"WwanHardwareEnabled")):
            raise NormalStop("wireless_off")
        login = b"/org/freedesktop/login1"
        if self.boolean(self.LOGIN, login, self.LOGIN + b".Manager", b"PreparingForShutdown"):
            raise NormalStop("shutdown")


class LiveGuard:
    def __init__(self, switches, withdraw):
        self.switches = switches
        self.withdraw = withdraw
        self.flight = FlightState()
        self.next_flight = self.next_power = self.next_switch = 0
        self.last = live_clock()
        self.deadline = self.last + 310 if PILOT else None
        self.service = None
        self.active = False
        self.measured = None
        self.group_started = None

    def before_command(self, kind, step):
        # Recheck switches immediately before each optional mode transition.
        if kind in ("lower", "enable"):
            self.check(force=True)
        if kind == "card":
            self.group_started = live_clock()
        elif kind in ("lower", "enable", "signal"):
            ensure(self.group_started is not None and live_clock() - self.group_started < 10,
                   "observation_age")
        if step is not None:
            self.active = True

    def check(self, *, force=False):
        now = live_clock()
        if STOPPING:
            raise NormalStop("stop")
        if self.deadline is not None and now >= self.deadline:
            raise TrialStop("pilot_timeout")
        if PILOT and self.measured is not None and now - self.measured >= 180:
            raise NormalStop("pilot_complete")
        if now - self.last > 10:
            self.withdraw()
            force = True
            # A set request must not use slot checks from before a sleep.
            if not self.active:
                raise TrialStop("startup_gap")
        self.last = now
        if force or now >= self.next_flight:
            if self.flight.read():
                raise NormalStop("flight")
            self.next_flight = now + 0.20
        if force or now >= self.next_switch:
            if not wwan_allowed():
                raise NormalStop("rfkill")
            self.switches.check()
            self.next_switch = now + 1
        if force or now >= self.next_power:
            operating_supply()
            check_pci_owner()
            if not missing(BOARD_PARAMS):
                ensure(status(BOARD_PARAMS / "fault") == "0\n", "board_fault")
            self.next_power = now + 2

    def __call__(self):
        self.check()
        if self.service is None:
            return False
        service = self.service
        for token in service.expire(time.monotonic()):
            pr_send(token, b"")
        req = pr_receive()
        if req is not None:
            for response in service.handle(req[0], req[1:], time.monotonic()):
                pr_send(req[0], response)
        return req is not None or bool(service.sessions)
