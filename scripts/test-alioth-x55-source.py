#!/usr/bin/env python3
"""Host checks for the X55M sources and redacted records, without build outputs."""
import argparse
import os
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
PREFIX = "test_alioth_cellular_"
HOST = (
    "observe", "oem", "ram", "fwguest", "start_sahara",
    "radio_wire", "radio_qmi", "radio_probe", "radio_reasons", "radio_pr",
    "radio_pr_gates", "radio_pr_probe", "radio_pr_service", "radio_pr_transport",
    "radio_iid3", "radio_tray", "radio_tray_probe", "radio_record", "radio_handoff",
    "radio_ram_build", "radio_ram_transport", "radio_ram_service", "radio_ram_probe",
    "radio_flow", "radio_flow_replay", "radio_power_build", "radio_power_probe", "radio_power_wire",
    "radio_status_probe", "radio_status_wire",
    "live_board", "live_ipcr", "live_monitor", "live_runtime", "live_pair", "live_record",
)
# The other methods in these test files use a kernel tree, images or modules.
METHODS = {
    "pcie.LinkReadback": (
        "two_observations_and_return_to_daily", "board_tree_and_ownership_must_match",
        "exact_ids_or_incomplete_without_exporting_input", "driver_and_policy_are_independent",
        "missing_and_disappearing_slot",
    ),
    "x55.StandaloneController": (
        "diskless_replay_rejects_missing_or_duplicate_evidence",
        "real_selector_against_synthetic_nodes",
    ),
    "start.Startup": ("trace_has_one_transfer_and_release", "first_independent_amss_confirmation"),
    "radio_build.RadioBuild": (
        "serial_console_taint_interleaving_preserves_failures", "guest_is_diskless_and_has_no_passthrough",
        "mismatched_builds_cannot_publish",
    ),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    os.environ.pop("ALIOTH_X55_E2E", None)
    sys.path.insert(0, str(TESTS))
    # The selector compiles its synthetic host peer under build/ in a
    # TemporaryDirectory. A fresh checkout has no build directory.
    build = ROOT / "build"
    if build.is_symlink():
        parser.error("expected a local build directory")
    build.mkdir(exist_ok=True)
    names = ["test_alioth_stock_modem", *(PREFIX + name for name in HOST)]
    for case, methods in METHODS.items():
        names.extend(f"{PREFIX}{case}.test_{method}" for method in methods)
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    if not result.wasSuccessful() or not result.testsRun or result.skipped:
        sys.exit(1)


if __name__ == "__main__":
    main()
