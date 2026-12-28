"""Single supervised RAM-only trial. No transport, reboot or unattended entry point."""
import hashlib
import os
import time
from pathlib import Path

START_MODULES = {
    "alioth_sahara.ko": "6875ad9130f5aca1ba2e0427ecf26f647e85364e5304e4da5822f198013ecef2",
    "alioth_x55_pci.ko": "310e910b92b59e0ec97f98b050bc0df38060c7d46f757a63d1b05161a7b16a7c",
}
CORE_PATH = Path("/usr/lib/modules/7.2.0/kernel/drivers/bus/mhi/host/mhi.ko.zst")
CORE_SHA = "ce4ce857868a52392f5382c65c242b124e75512e042ab4d7490d9aaefc36c108"


def verify_modules(modules):
    ensure(modules.keys() == START_MODULES.keys(), "module_set")
    for name, digest in START_MODULES.items():
        ensure(hashlib.sha256(modules[name]).hexdigest() == digest, "module_integrity")


def core_module():
    ensure(CORE_PATH.resolve(strict=True) == CORE_PATH and
           hashlib.sha256(CORE_PATH.read_bytes()).hexdigest() == CORE_SHA, "mhi_version")
    if missing(Path("/sys/module/mhi")):
        checked_run("/usr/bin/insmod", CORE_PATH)
    ensure(Path("/sys/module/mhi").is_dir(), "shared_mhi")


def run_once(modules):
    """Caller supplies the checked trial modules and owns the return to daily."""
    trial_gates()
    recovery()
    verify_modules(modules)
    os.umask(0o077)
    # Keep a one-shot marker for this boot, including on an aborted load.
    os.close(os.open("/run/alioth-x55-used", os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o400))
    core_module()
    emit(phase="gates", **supply())
    with ram_storage() as directory:
        for name, module in modules.items():
            with (FW_ROOT / name).open("xb") as stream:
                ensure(stream.write(module) == len(module), "module_copy")
            (FW_ROOT / name).chmod(0o400)
        stage_files(directory)
        seal_ram()
        verify_modules({name: (FW_ROOT / name).read_bytes() for name in START_MODULES})
        emit(phase="sealed", oem_count=len(X55), private_count=len(PARTS), **supply())
        with search_ram():
            checked_run("/usr/bin/insmod", FW_ROOT / "alioth_sahara.ko")
            initial = parse_client(status(SAHARA_DRIVER / "boot_status"))
            ensure(initial["sbl"] == initial["amss"] == 0 and not initial["requested"]
                   and initial["error"] == "none" and not initial["unknown"], "sahara_busy")
            ensure(missing(SLOT / "driver") and missing(Path("/sys/module/mhi_pci_generic"))
                   and search_path() == bytes(FW_ROOT), "binding_changed")
            with watch(directory) as handles:
                emit(phase="opt_in", **supply())
                started = time.monotonic()
                checked_run("/usr/bin/insmod", FW_ROOT / "alioth_x55_pci.ko", "alioth_sdx55m=1",
                            timeout=22)
                observe(handles, started)
    ensure(missing(FW_ROOT), "cleanup")
    emit(phase="clean", **supply())
