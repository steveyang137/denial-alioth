"""Reproducible data-only archives published into new build output directories."""
import gzip
import hashlib
import io
from pathlib import Path
import tarfile
import tempfile


def digest(data):
    return hashlib.sha256(data).hexdigest()


def _name(name):
    path = Path(name)
    require(name and name != "." and not path.is_absolute() and ".." not in path.parts
            and path.as_posix() == name and not any(ord(c) < 32 or c == "\\" for c in name),
            f"invalid name: {name!r}")
    return name


def require(ok, message):
    if not ok:
        raise ValueError(message)


def tree(directory):
    files = {}
    require(directory.is_dir() and not directory.is_symlink(), f"missing directory: {directory}")
    for path in sorted(directory.rglob("*")):
        require(not path.is_symlink(), f"no symlinks allowed in the bundle: {path}")
        if not path.is_dir():
            require(path.is_file(), f"unexpected file type: {path}")
            files[_name(path.relative_to(directory).as_posix())] = path.read_bytes()
    return files


def sums(files):
    return "".join(f"{digest(files[key])}  {_name(key)}\n" for key in sorted(files)).encode()


def archive(files):
    require(bool(files), "empty archive")
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, filename="", compresslevel=9) as z:
        with tarfile.open(fileobj=z, mode="w", format=tarfile.PAX_FORMAT) as tar:
            for name, data in sorted(files.items()):
                info = tarfile.TarInfo(_name(name))
                info.size = len(data)
                info.mode = 0o644
                info.mtime = 1787961600
                tar.addfile(info, io.BytesIO(data))
    data = out.getvalue()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        members = tar.getmembers()
        require([m.name for m in members] == sorted(files) and
                all(m.isfile() and tar.extractfile(m).read() == files[m.name] for m in members),
                "archive readback failure")
    return data


def publish(output, files, check=False):
    require(bool(files), "empty output")
    require(not output.is_symlink() and output.resolve() == output.absolute(),
            f"unexpected output path: {output}")
    if output.exists() or check:
        require(tree(output) == files, f"existing output differs: {output}")
        return
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".stage-") as temp:
        candidate = Path(temp) / "bundle"
        for name, data in files.items():
            target = candidate / _name(name)
            target.parent.mkdir(exist_ok=True, parents=True)
            with target.open("xb") as f:
                f.write(data)
        require(tree(candidate) == files, "bundle verification failure")
        candidate.rename(output)
