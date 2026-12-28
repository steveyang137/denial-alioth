"""Compose the K40 RAM helpers. No network, device access or boot command."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def library():
    fat = (ROOT / "scripts/alioth_fat16.py").read_text()
    # Bring only the FAT reader and the allowlist into the device process.
    return "\n".join((
        "import struct",
        fat[fat.index("def require("):fat.index("# Published alioth")],
        fat[fat.index("X55 = {"):fat.index("# These are directory sizes")],
        (HERE / "oem.py").read_text(),
        (HERE / "handset.py").read_text(),
    ))


def trial_library():
    return "\n".join([library(), *((HERE / name).read_text()
                                    for name in ("ram.py", "observe.py", "trial.py"))])


def inspector():
    return library() + """
try:
    print('K40-SOURCE ' + json.dumps(inspect_active(), separators=(',', ':'), sort_keys=True))
except TrialStop as e:
    sys.exit('K40-STOP ' + str(e))
except (OSError, ValueError, struct.error) as e:
    sys.exit('K40-STOP ' + type(e).__name__)
"""


def rehearsal():
    """A disposable public test string only. Never change firmware search or load a module."""
    return library() + (HERE / "ram.py").read_text() + """
try:
    handset(trial=False)
    supply()
    no_fallback()
    ensure(search_path().rstrip(b'\\n') == KUPFER and missing(Path(os.fsdecode(KUPFER)) / FW_SUB),
           'kupfer_fallback')
    with ram_storage() as directory:
        sample = b'alioth-x55-test' * 100000
        (directory / 'sample').write_bytes(sample)
        with (directory / 'sample').open('rb') as src:
            dest = os.open(directory / 'copy', os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400)
            try:
                copy_exact(src.fileno(), dest, len(sample))
            finally:
                os.close(dest)
        seal_ram()
        ensure((directory / 'copy').read_bytes() == sample, 'readback')
    ensure(missing(FW_ROOT), 'ram_cleanup')
    print('K40-RAM ' + json.dumps(dict(no_swap=True, read_only=True, removed=True, **supply())))
except TrialStop as e:
    sys.exit('K40-STOP ' + str(e))
except (OSError, subprocess.SubprocessError, ValueError) as e:
    sys.exit('K40-STOP ' + type(e).__name__ + ' ' + str(getattr(e, 'errno', None)))
"""
