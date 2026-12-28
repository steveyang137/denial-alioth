"""One supervised RAM boot. The external operator owns the normal reboot."""
import hashlib
import os
from pathlib import Path
import time


RADIO_MODULES = {
    "alioth_sahara.ko": "6875ad9130f5aca1ba2e0427ecf26f647e85364e5304e4da5822f198013ecef2",
    "alioth_ipcr.ko": "da46db8ba2395cfaf5a67cf02b823dd334d60bb62bb26e0e24aeef4a25841063",
    "alioth_x55_pci.ko": "92eb4e56a0f0ab71af0ddfeeb888ad55334a77d414fa2520d9c9ed1b70704ee7",
}


def radio_verify(modules):
    ensure(modules.keys() == RADIO_MODULES.keys(), "module_set")
    for name, digest in RADIO_MODULES.items():
        ensure(hashlib.sha256(modules[name]).hexdigest() == digest, "module_integrity")


def radio_once(modules):
    trial_gates()
    recovery()
    radio_verify(modules)
    ensure(missing(Path("/sys/module/alioth_ipcr")) and missing(RADIO_DRIVER), "existing_ipcr")
    os.umask(0o077)
    os.close(os.open("/run/alioth-x55-used", os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o400))
    core_module()
    emit(phase="gates", **supply())
    with ram_storage() as directory:
        for name in RADIO_MODULES:
            with (FW_ROOT / name).open("xb") as stream:
                ensure(stream.write(modules[name]) == len(modules[name]), "module_copy")
            (FW_ROOT / name).chmod(0o400)
        stage_files(directory)
        seal_ram()
        radio_verify({name: (FW_ROOT / name).read_bytes() for name in RADIO_MODULES})
        emit(phase="sealed", oem_count=len(X55), private_count=len(PARTS), **supply())
        with search_ram():
            for name in ("alioth_sahara.ko", "alioth_ipcr.ko"):
                checked_run("/usr/bin/insmod", FW_ROOT / name)
            initial = parse_client(status(SAHARA_DRIVER / "boot_status"))
            ensure(initial["sbl"] == initial["amss"] == 0 and not initial["requested"]
                   and initial["error"] == "none" and not initial["unknown"], "sahara_busy")
            ensure(radio_status() == {}, "ipcr_busy")
            ensure(missing(SLOT / "driver") and missing(Path("/sys/module/mhi_pci_generic"))
                   and missing(Path("/sys/module/mhi_net"))
                   and search_path() == bytes(FW_ROOT), "binding_changed")
            with watch(directory) as handles:
                emit(phase="opt_in", **supply())
                started = time.monotonic()
                checked_run("/usr/bin/insmod", FW_ROOT / "alioth_x55_pci.ko", "alioth_sdx55m=1",
                            timeout=22)
                RadioTrial(handles, started).run()
    ensure(missing(FW_ROOT), "cleanup")
    emit(phase="clean", **supply())
