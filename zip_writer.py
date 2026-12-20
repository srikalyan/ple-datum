"""Publish ZIP archives and Word packages in the task with python3 -I -S."""

import hashlib
import json
import os
import stat
import sys
import unicodedata
import zipfile
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path

LIMIT = 64 << 20


def check_names(names):
    if not 1 <= len(names) <= 512:
        raise ValueError("Select 1 to 512 regular files")
    files, folders = set(), set()
    for name in names:
        parts = name.split("/")
        if (
            not name.isprintable()
            or "\\" in name
            or ":" in name
            or any(p in ("", ".", "..") or p.endswith((" ", ".")) for p in parts)
        ):
            raise ValueError(f"Need a relative file name with / separators: {name!r}")
        key = Path(unicodedata.normalize("NFC", name).casefold())
        if key in files or key in folders or files.intersection(key.parents):
            raise ValueError(f"Ambiguous member name: {name!r}")
        files.add(key)
        folders.update(key.parents)


@contextmanager
def directory(path, *, create=False):
    with ExitStack() as stack:
        fd = None
        for part in path.parts or (".",):
            flags = os.O_DIRECTORY | os.O_NOFOLLOW
            try:
                fd = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, dir_fd=fd)
                fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def read_member(path, prior, remaining):
    with directory(path.parent) as parent:
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= remaining:
            raise ValueError(f"Empty, linked, non-regular, or over 64 MiB total: {path}")
        if prior and os.path.samestat(info, prior):
            raise ValueError("Do not include the destination in the new package")
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            if not os.path.samestat(info, os.fstat(fd)):
                raise ValueError(f"File changed before read: {path}")
            data = source.read(info.st_size + 1)
            if len(data) != info.st_size or os.fstat(fd).st_ctime_ns != info.st_ctime_ns:
                raise ValueError(f"File changed during read: {path}")
            return data


def destination(parent, name):
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not (
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and info.st_mode & 0o222
        and os.access(name, os.W_OK, dir_fd=parent, follow_symlinks=False)
    ):
        raise ValueError("Destination must be writable and free of links")
    return info


@contextmanager
def staged(path, *, create=False):
    """Install a complete file only after the caller has verified it."""
    with directory(path.parent, create=create) as parent:
        prior = destination(parent, path.name)
        temp = ".datum-" + os.urandom(12).hex()
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "w+b") as stream:
                yield stream, prior
                if prior:
                    os.fchmod(fd, prior.st_mode & 0o777)
                else:
                    # Single process in the task. Expose a normal output mode
                    # only once all members have passed verification.
                    mask = os.umask(0o077)
                    os.umask(mask)
                    os.fchmod(fd, 0o666 & ~mask)
            current = destination(parent, path.name)
            if prior is None:
                os.link(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            elif (
                current
                and os.path.samestat(prior, current)
                and prior.st_ctime_ns == current.st_ctime_ns
            ):
                os.replace(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
            else:
                raise ValueError("Destination changed before replacement")
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=parent)


def package(path, root, members):
    if path.suffix.lower() != ".zip":
        raise ValueError("Choose a .zip destination")
    check_names(members)
    with staged(path) as (stream, prior):
        remaining, hashes = LIMIT, {}
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            for name in members:
                data = read_member(root / name, prior, remaining)
                remaining -= len(data)
                hashes[name] = hashlib.sha256(data).digest()
                # Fixed ZIP dates omit timestamps and machine-specific metadata.
                archive.writestr(zipfile.ZipInfo(name), data, zipfile.ZIP_DEFLATED)
        size = stream.tell()
        with zipfile.ZipFile(stream) as archive:
            if archive.namelist() != members or any(
                hashlib.sha256(archive.read(n)).digest() != hashes[n] for n in members
            ):
                raise ValueError("Archive readback mismatch")
    return json.dumps({"verified": len(members), "bytes": size, "members": members})


def word(path, upload, digest, previous):
    if path.suffix.lower() != ".docx" or not upload.match("/tmp/.datum-word-*"):
        raise ValueError("Invalid DOCX staging paths")
    try:
        with staged(path, create=True) as (stream, prior):
            if (
                prior
                and prior.st_size
                and (
                    not previous
                    or hashlib.sha256(read_member(path, None, LIMIT)).hexdigest() != previous
                )
            ):
                raise ValueError(
                    "Existing or modified document. Inspect it and use template-aware tools."
                )
            stream.write(read_member(upload, prior, LIMIT))
            stream.seek(0)
            if hashlib.sha256(stream.read()).hexdigest() != digest:
                raise ValueError("DOCX upload mismatch")
    finally:
        with suppress(FileNotFoundError):
            upload.unlink()


if __name__ == "__main__":
    try:
        if sys.argv[1] == "--docx":
            word(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5])
        elif sys.argv[1] == "--zip":
            print(package(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:]))
        else:
            raise ValueError("Expected a package type")
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        sys.exit(f"Packaging failed: {exc}")
