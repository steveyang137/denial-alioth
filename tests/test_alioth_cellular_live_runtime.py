"""Replay the released service with synthetic switches, clocks and a fake PCI peer only."""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import runpy
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
LIVE = HERE.parent / "cellular/live"
BUNDLE = runpy.run_path(str(LIVE / "bundle.py"))
LIB = BUNDLE["library"]()
MONITOR = runpy.run_path(str(HERE / "test_alioth_cellular_live_monitor.py"))


class Switches:
    LOGIN, NM = "login", "nm"

    def __init__(self):
        self.checks = 0
        self.closed = self.off = False

    def check(self):
        self.checks += 1
        if self.off:
            raise ValueError("offline")

    def owner(self, service):
        return True

    def close(self):
        self.closed = True


class Runtime(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.t = t = {}
        exec(LIB, t)
        self.log = []
        self.switches = Switches()
        settings = self.root / "denial"
        settings.mkdir()
        self.doc = settings / "settings.json"
        self.doc.write_text('{"plugins":{}}')
        self.battery = self.root / "qcom-battery"
        self.battery.mkdir()
        self.charger = self.root / "charger"
        self.charger.mkdir()
        (self.charger / "online").write_text("0")
        for k, v in (("temp", 290), ("capacity", 80), ("present", 1)):
            (self.battery / k).write_text(str(v))
        self.latch = self.root / "state"
        self.latch.mkdir()
        self.owner = self.root / "owner"
        self.rfkill = self.root / "rfkill"
        self.rfkill.mkdir()
        self.pending = self.latch / "pending"
        self.area = self.root / "alioth-x55-live"
        self.params = self.root / "board"
        self.time = [2.223]
        self.slot = self.root / "slot"
        self.slot.mkdir()
        t.update(PILOT=False, LIVE_UID=os.getuid(), LIVE_SETTINGS=settings, LIVE_BATTERY=self.battery,
                 LIVE_CHARGER=self.charger,
                 LIVE_LATCH=self.latch, LIVE_FS=self.owner, LIVE_RFKILL=self.rfkill, LIVE_MANAGER=self.root / "mm",
                 LIVE_PIN=self.root / "modprobe.d/live.conf", BOARD_PARAMS=self.params, SLOT=self.slot,
                 GENERIC_PCI=self.root / "mhi-pci-generic", PCI_DRIVER=self.root / "alioth-x55-pci",
                 FW_ROOT=self.root / "sealed", STATUS_RUN=str(self.root),
                 STATUS_OWNER=(os.getuid(), os.getgid()), event=self.event,
                 SystemSwitches=lambda: self.switches, live_clock=lambda: self.time[0])
        directory = t["safe_directory"]
        t["safe_directory"] = lambda p: directory(p, os.getuid())
        self.safe_missing = lambda p: (True if p.is_relative_to("/sys/module") else not os.path.lexists(p))
        t["missing"] = self.safe_missing
        t["search_path"] = lambda: t["KUPFER"]

    def event(self, name, **counts):
        self.log.append((name, counts))

    def test_fixed_profile(self):
        self.assertEqual(tuple(self.t["LIVE_MODULES"]), BUNDLE["STACK"])
        self.assertNotIn("def pr_once", LIB)
        self.assertNotIn("def trial_gates", LIB)
        self.assertNotIn("def status_drawn", LIB)
        self.assertNotIn("handset(trial=True)", LIB)
        self.assertFalse(self.t["ALLOW_STATUS_WAKE"])
        self.assertEqual(self.t["RAM_LIMIT"], 128 * 1024)
        self.assertEqual(len(self.t["RAM_NAMES"]), 2)
        if BUNDLE["OUT"].is_dir():
            self.assertEqual({k: hashlib.sha256(v).hexdigest()
                              for k, v in BUNDLE["pinned_modules"]().items()}, self.t["LIVE_MODULES"])

    def make_idle_generic(self):
        t = self.t
        t["status"] = lambda p: p.read_text()
        self.params.mkdir()
        (self.params / "phase").write_text("5\n")
        (self.params / "fault").write_text("0\n")
        (self.slot / "driver_override").write_text("alioth-x55-pci\n")
        t["PCI_DRIVER"].mkdir()
        generic, driver = t["LIVE_MANAGER"], t["GENERIC_PCI"]
        generic.mkdir()
        driver.mkdir()
        (generic / "holders").mkdir()
        (generic / "drivers").mkdir()
        (generic / "drivers/pci:mhi-pci-generic").symlink_to(driver)
        (generic / "refcnt").write_text("0\n")
        (generic / "initstate").write_text("live\n")
        (driver / "module").symlink_to(generic)
        (driver / "bind").touch()
        return generic, driver

    def test_unbound_udev_module_never_owns_the_endpoint(self):
        t = self.t
        guard = t["LiveGuard"](self.switches, self.fail)
        guard.check()
        generic, driver = self.make_idle_generic()
        guard.check(force=True)
        self.assertFalse((self.slot / "driver").exists())
        (self.slot / "driver").symlink_to(t["PCI_DRIVER"])
        guard.check(force=True)
        for path, bad in ((generic / "refcnt", "1\n"), (generic / "initstate", "coming\n"),
                          (self.params / "phase", "4\n"), (self.slot / "driver_override", "mhi-pci-generic\n")):
            previous = path.read_text()
            path.write_text(bad)
            with self.subTest(path=path.name), self.assertRaises(t["TrialStop"]):
                guard.check(force=True)
            path.write_text(previous)
        for path in (driver / "0002:01:00.0", driver / "0003:01:00.0", generic / "holders/consumer",
                     generic / "drivers/extra"):
            path.symlink_to(self.slot)
            with self.subTest(path=path.name), self.assertRaisesRegex(t["TrialStop"], "generic_busy"):
                guard.check(force=True)
            path.unlink()
        (self.slot / "driver").unlink()
        (self.slot / "driver").symlink_to(driver)
        with self.assertRaisesRegex(t["TrialStop"], "pci_ownership"):
            guard.check(force=True)

    def test_no_unload_of_generic_and_no_driver_before_board_ready(self):
        t = self.t
        generic, driver = self.make_idle_generic()
        (self.params / "vectors").write_text("0\n")
        t["checked_run"] = Mock(side_effect=AssertionError)
        t["disown_modules"]()
        self.assertTrue(generic.exists() and driver.exists())
        self.params.rename(self.root / "not-ready")
        with self.assertRaisesRegex(t["TrialStop"], "early_driver"):
            t["check_pci_owner"]()

    def test_power4_pilot_pci_observation_and_fault_controls(self):
        # Replay only the observed, idle post-stop PCI state. No inference
        # about delivery of actual MSI, BHI or radio status in this pilot.
        record = json.loads((HERE / "fixtures/k40-x55-live.json").read_text())
        first = record["pilots"][0]
        self.assertEqual(first["events"], ["verified pilot=1", "withdrawn readings=0",
                                           "failed_pci_slot", "emergency_cleanup"])
        self.assertEqual(first["after_reboot"], {"power4": True, "slot": "b", "pcie2": "disabled",
                         "domain2_devices": 0, "board_module": False, "pilot_files": False,
                         "daily_service_installed": False})
        seen = first["after_stop"]
        self.assertTrue(seen["generic_registered"] and seen["search_path_restored"])
        self.assertFalse(seen["bound"] or seen["generic_users"] or seen["generic_bindings"] or
                         seen["mhi_net"] or seen["private_mount"])
        t = self.t
        self.slot = self.slot.rename(self.root / "0002:01:00.0")
        bridge = self.root / "0002:00:00.0"
        bridge.mkdir()
        generic, driver = self.make_idle_generic()
        dt = self.root / "tree"
        rc = dt / "soc@0/pcie@1c10000"
        ep = rc / "pcie@0/wwan@0"
        ep.mkdir(parents=True)
        (dt / "aliases").mkdir()
        (dt / "aliases/alioth-modem").write_bytes(b"/soc@0/pcie@1c10000/pcie@0/wwan@0\0")
        (ep.parent / "aspm-no-l0s").touch()
        (ep / "denial,x55-live").touch()
        (ep / "qcom,flashless").touch()
        (ep / "compatible").write_bytes(b"pci17cb,0306\0")
        (ep / "reg").write_bytes(bytes([0, 1]) + bytes(18))
        for d in (ep, rc):
            (d / "status").write_bytes(b"okay\0")
        (bridge / "of_node").symlink_to(ep.parent)
        (self.slot / "of_node").symlink_to(ep)
        (self.slot / "iommu_group").mkdir()
        notes = self.root / "notes"
        notes.write_bytes(t["POWER4_ID"])
        t.update(DT=dt, RC=rc, SLOT=self.slot, kernel_args=lambda k: ["_b"],
                 Path=lambda p: notes if p == "/sys/kernel/notes" else Path(p))
        for name in ("phase", "fault", "vectors"):
            (self.params / name).write_text(str(seen[name]) + "\n")
        ids = (seen["pci"] + ":" + seen["subsystem"]).split(":")
        for name, value in zip(("vendor", "device", "subsystem_vendor", "subsystem_device"), ids, strict=True):
            (self.slot / name).write_text("0x" + value + "\n")
        (self.slot / "iommu_group/type").write_text(seen["iommu"] + "\n")
        (self.slot / "current_link_width").write_text(str(seen["width"]) + "\n")
        (self.slot / "driver_override").write_text(seen["driver_override"] + "\n")
        t["attached_board"]()
        for path, value in ((self.slot / "vendor", "0xfffe"), (self.slot / "subsystem_device", "0x010b"),
                            (self.params / "fault", "-19"), (self.params / "vectors", "1"),
                            (self.slot / "iommu_group/type", "identity"), (generic / "refcnt", "1"),
                            (self.slot / "current_link_width", "0")):
            with self.subTest(path=path.name):
                previous = path.read_text()
                path.write_text(value + "\n")
                with self.assertRaises(t["TrialStop"]):
                    t["attached_board"]()
                path.write_text(previous)
        (driver / self.slot.name).symlink_to(self.slot)
        with self.assertRaisesRegex(t["TrialStop"], "generic_busy"):
            t["attached_board"]()

    def test_flight_default_atomic_switch_and_invalid_state(self):
        flight = self.t["FlightState"]()
        self.assertFalse(flight.read())
        self.assertFalse(flight.read())
        for val in (True, False):
            other = self.root / "candidate"
            other.write_text(json.dumps({"plugins": {"denial.airplane_mode": json.dumps({"enabled": val})}}))
            other.replace(self.doc)
            self.assertIs(flight.read(), val)
        for bad in ({}, {"plugins": []}, {"plugins": {"denial.airplane_mode": True}},
                    {"plugins": {"denial.airplane_mode": '{"enabled":1}'}}):
            self.doc.write_text(json.dumps(bad))
            with self.assertRaises(self.t["TrialStop"]):
                flight.read()
        self.doc.unlink()
        self.doc.symlink_to(self.battery / "present")
        with self.assertRaises(OSError):
            flight.read()

    def test_disabled_radios_and_power_limits(self):
        guard = self.t["LiveGuard"](self.switches, lambda: None)
        guard.check()
        self.assertEqual(self.switches.checks, 1)
        for file, value in (("temp", "400"), ("temp", "49"), ("capacity", "19")):
            path = self.battery / file
            previous = path.read_text()
            path.write_text(value)
            with self.assertRaisesRegex(self.t["NormalStop"], "battery"):
                guard.check(force=True)
            path.write_text(previous)
        block = self.rfkill / "rfkill0"
        block.mkdir()
        for k, v in (("type", "wlan"), ("soft", "1"), ("hard", "1")):
            (block / k).write_text(v)
        guard.check(force=True)
        (block / "type").write_text("wwan")
        for k in ("soft", "hard"):
            with self.assertRaisesRegex(self.t["NormalStop"], "rfkill"):
                guard.check(force=True)
            (block / k).write_text("0")
        guard.check(force=True)
        (self.charger / "online").write_text("1")
        (self.charger / "health").write_text("Overheat")
        with self.assertRaisesRegex(self.t["NormalStop"], "charger"):
            guard.check(force=True)
        (self.charger / "health").write_text("Good")
        guard.check(force=True)
        self.t["PILOT"] = True
        self.t["usb_supply"] = Mock(side_effect=self.t["TrialStop"]("usb"))
        with self.assertRaisesRegex(self.t["TrialStop"], "usb"):
            guard.check(force=True)

    def test_shutdown_and_flight_prevent_next_action(self):
        t = self.t
        guard = t["LiveGuard"](self.switches, lambda: None)
        guard.check()
        guard.before_command("card", None)
        self.doc.write_text(json.dumps({"plugins": {"denial.airplane_mode": '{"enabled":true}'}}))
        with self.assertRaisesRegex(t["NormalStop"], "flight"):
            guard.before_command("enable", None)
        t["stop_requested"](None, None)
        with self.assertRaisesRegex(t["NormalStop"], "stop"):
            guard()

    def test_recheck_after_sleep_and_expired_group(self):
        cleared = []
        t = self.t
        guard = t["LiveGuard"](self.switches, lambda: cleared.append(True))
        guard.check()
        guard.before_command("card", None)
        self.time[0] += 15
        with self.assertRaisesRegex(t["TrialStop"], "startup_gap"):
            guard.check()
        guard.active = True
        guard.check()
        self.assertEqual(len(cleared), 2)
        with self.assertRaisesRegex(t["TrialStop"], "observation_age"):
            guard.before_command("signal", 4)
        guard.before_command("card", 0)
        guard.before_command("signal", 4)

    def test_real_reading_protocol_and_withdraw(self):
        t = self.t
        t["time"] = SimpleNamespace(CLOCK_BOOTTIME=7, clock_gettime_ns=lambda _: int(self.time[0] * 1e9))
        with t["status_channel"]({}) as (_, fd):
            r = t["Reading"](fd)
            r.update("searching", -140)
            path = self.area / "reading"
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)
            self.assertEqual(path.read_bytes(), b"X55v2 1 2220 no-sim searching lte -140\n")
            with path.open() as first:
                self.time[0] += 5
                r.update("not_registered", -44)
                self.assertNotEqual(os.fstat(first.fileno()).st_ino, path.stat().st_ino)
                self.assertEqual(path.read_bytes(), b"X55v2 2 7220 no-sim not_registered lte -44\n")
            r.clear()
            self.assertFalse(path.exists())
            for bad in ("registered", "offline", "not_registered\n", 0, None):
                with self.assertRaises(t["TrialStop"]):
                    r.update(bad, -90)
            self.time[0] += 10
            for bad in (True, -141, -43, -90.0):
                with self.assertRaises(t["TrialStop"]):
                    r.update("searching", bad)
            r.update("searching", -90)
            self.assertIn(b"X55v2 3 ", path.read_bytes())
            self.assertEqual(list(self.area.iterdir()), [path])
        self.assertFalse(self.area.exists())
        self.assertEqual(self.log, [("first_signal", {})])


    def fake_run(self, operation):
        t = self.t
        t.update(handset=lambda **_: None, system_shape=lambda: None, bring_up=operation,
                 search_path=lambda: t["KUPFER"])
        t["run_live"]()

    def test_bad_previous_boot_cannot_touch_device(self):
        self.pending.write_bytes(b"v1\n")
        self.t["handset"] = Mock(side_effect=AssertionError)
        self.t["run_live"]()
        self.assertTrue(self.pending.is_file())
        self.assertFalse(self.owner.exists())
        self.assertEqual(self.log, [("previous_failure", {})])

    def test_start_failure_suppresses_reboot_attempt_and_clears_status(self):
        def fault(guard, reading):
            self.assertEqual(self.pending.read_bytes(), b"v1\n")
            self.assertEqual((self.owner / "mode").read_bytes(), b"daily")
            self.assertTrue((self.owner / "owned").exists())
            reading.update("searching", -90)
            raise self.t["TrialStop"]("unexpected_sim")

        with self.assertRaisesRegex(self.t["TrialStop"], "unexpected_sim"):
            self.fake_run(fault)
        self.assertFalse(self.area.exists())
        self.assertTrue(self.pending.exists())
        self.assertFalse((self.owner / "completed").exists())
        self.fake_run(lambda *_: self.fail("retried"))
        self.assertEqual(self.log[-1][0], "previous_failure")

    def test_orderly_stop_releases_only_after_cleanup(self):
        def stop(guard, reading):
            self.assertTrue(self.pending.exists())
            reading.update("searching", -90)
            raise self.t["NormalStop"]("flight")

        self.fake_run(stop)
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.area.exists())
        self.assertTrue((self.owner / "completed").exists())
        self.fake_run(lambda *_: self.fail("retried"))
        self.assertEqual(self.log[-1][0], "already_attempted")

    def test_reap_crash_never_clears_persistent_failure(self):
        t = self.t
        t["search_path"] = lambda: t["KUPFER"] + b"\n"
        t["acquire"]()
        self.area.mkdir()
        (self.area / "reading").write_text("old")
        search = self.root / "parameter"
        search.write_bytes(bytes(t["FW_ROOT"]))
        t.update(search_path=search.read_bytes, SEARCH=search)
        t["reap_failed"]()
        self.assertFalse(self.area.exists())
        self.assertTrue(self.pending.exists())
        self.assertEqual(search.read_bytes(), t["KUPFER"] + b"\n")
        self.assertEqual(self.log[-1][0], "emergency_cleanup")

    def test_failed_teardown_keeps_latch(self):
        def stop(guard, reading):
            self.t["FW_ROOT"].mkdir()
            raise self.t["NormalStop"]("stop")
        with self.assertRaisesRegex(self.t["TrialStop"], "incomplete_cleanup"):
            self.fake_run(stop)
        self.assertTrue(self.pending.exists())

    def test_failed_module_removal_does_not_unload_foreign_code(self):
        t = self.t
        t["acquire"]()
        calls = []
        loaded = {Path("/sys/module") / k for k in ("mhi", "alioth_x55_board", "alioth_x55_pci",
                                                      "alioth_ipcr", "alioth_sahara")}
        def run(cmd, module, **opts):
            self.assertEqual(cmd, "/usr/bin/rmmod")
            calls.append(module)
            loaded.remove(Path("/sys/module") / module)

        t.update(missing=lambda p: p not in loaded and self.safe_missing(p), checked_run=run)
        with self.assertRaisesRegex(t["TrialStop"], "module_owner"):
            t["disown_modules"]()
        self.assertFalse(calls)
        order = ["alioth_x55_pci", "alioth_ipcr", "alioth_sahara"]
        for name in order:
            (self.owner / name).write_text("1")
        t["disown_modules"]()
        self.assertEqual(calls, order)
        self.assertEqual({p.name for p in loaded}, {"mhi", "alioth_x55_board"})

    def test_bundled_driver_monitors_180_seconds_after_first_reading(self):
        t = self.t
        peer = MONITOR["Peer"]()
        peer.clock_gettime_ns = lambda clk: int(peer.clock_gettime(clk) * 1e9)
        t.update(time=peer, live_clock=lambda: peer.now, PILOT=True,
                 controller=lambda: "mhi4", drain=peer.drain, radio_sample=peer.sample,
                 radio_write=peer.write, radio_read=peer.read, usb_supply=lambda: None,
                 attached_board=lambda: None, take_module=lambda *_: None)
        saved = []
        current = [t["KUPFER"]]
        t["search_path"] = lambda: current[0]
        t["status"] = lambda p: "4\n" if p.name == "vectors" else peer.status(p)
        class PathContext:
            def close(self):
                current[0] = t["KUPFER"]

        def run(guard, reading):
            current[0] = bytes(t["FW_ROOT"])
            old = reading.update
            def update(*args):
                old(*args)
                saved.append((self.area / "reading").read_text())
            reading.update = update
            t["observe"](guard, reading, peer.handles, PathContext())
        t.update(handset=lambda **_: None, system_shape=lambda: None, bring_up=run)
        t["run_live"]()
        self.assertEqual(len(saved), 36)
        self.assertEqual([int(s.split()[1]) for s in saved], list(range(1, 37)))
        self.assertIn("no-sim searching lte -78", saved[0])
        self.assertIn("no-sim not_registered lte -114", saved[-1])
        self.assertFalse(self.pending.exists())
        self.assertFalse(self.area.exists())
        self.assertEqual([c["readings"] for e, c in self.log if e == "progress"], [12, 24, 36])
        self.assertEqual([c["milliseconds"] for e, c in self.log if e == "longest_gap"], [5000])
        self.assertEqual(self.log[-2:], [("pilot_complete", {}), ("clean", {})])
        self.assertEqual([kind for kind, _ in peer.sent if kind in ("enable", "lower", "scan")],
                         ["lower", "enable"])
        self.assertEqual(peer.closed, len(peer.sent))
        self.assertLess(peer.now, 310)

    def test_pilot_rejects_stale_final_or_intermittent_readings(self):
        t = self.t
        now = [3000]
        t.update(PILOT=True, time=SimpleNamespace(CLOCK_BOOTTIME=7,
                 clock_gettime_ns=lambda _: now[0] * 1_000_000))
        with t["status_channel"]({}) as (_, fd):
            r = t["Reading"](fd)
            for _ in range(23):
                r.update("not_registered", -90)
                now[0] += 5000
            with self.assertRaisesRegex(t["TrialStop"], "insufficient_readings"):
                r.verify_pilot()
            r.update("searching", -91)
            now[0] += 11999
            r.verify_pilot()
            now[0] += 1
            with self.assertRaisesRegex(t["TrialStop"], "stale_pilot"):
                r.verify_pilot()
            r.update("searching", -88)
            now[0] += 5000
            r.update("searching", -87)
            with self.assertRaisesRegex(t["TrialStop"], "stale_pilot"):
                r.verify_pilot()

    def test_pilot_reports_only_known_controller_stages(self):
        t = self.t
        t.update(PILOT=True)
        t["emit"](phase="probe", driver="unknown")
        t["emit"](phase="probe", driver="bhi")
        t["emit"](phase="probe", driver="check_pbl")
        t.update(PILOT=False)
        t["emit"](phase="probe", driver="bhi")
        self.assertEqual(self.log, [("controller_bhi", {}), ("controller_check_pbl", {})])

    def test_late_mission_does_not_reserve_five_minutes_for_a_scan(self):
        peer = MONITOR["Peer"](finish=1)
        t = self.t
        def sample(ctrl):
            state = peer.sample(ctrl)
            if peer.now < 35:
                state.update(amss=0, driver="bhi", cached="sbl", runtime_bound=False)
            return state
        t.update(time=peer, controller=lambda: "mhi4", drain=peer.drain, radio_sample=sample,
                 radio_write=peer.write, radio_read=peer.read, status=peer.status)
        with self.assertRaisesRegex(MONITOR["Stop"], "finished"):
            t["live_monitor"](peer.handles, peer.guard, peer.publish, peer.withdraw, peer.ready)
        self.assertGreater(peer.now, 100)
        self.assertLess(peer.now, 175)
        self.assertNotIn("scan", [kind for kind, _ in peer.sent])
        self.assertEqual(peer.signals, 1)


if __name__ == "__main__":
    unittest.main()
