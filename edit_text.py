"""Replace one exact occurrence inside an isolated task. Standard library only."""

import os
import stat
import sys
import warnings
from contextlib import ExitStack, suppress
from pathlib import Path

LIMIT = 2 << 20


def revision(data, old, new, python):
    if not old or old == new or b"\0" in data or "\0" in new:
        raise ValueError("Use different UTF-8 text and a nonempty search string")
    data.decode("utf-8")
    needle = old.encode()
    first = data.find(needle)
    if first < 0 or first != data.rfind(needle):
        raise ValueError("Expected one match. Reread the file and include unique context.")
    updated = data.replace(needle, new.encode(), 1)
    if not updated or len(updated) > LIMIT:
        raise ValueError("Empty or oversized result")
    if python:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            compile(updated, "<proposed edit>", "exec")
    return updated


def edit(path, old, new):
    with ExitStack() as stack:
        parent = None
        for part in path.parent.parts:
            parent = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        name = path.name
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not info.st_mode & 0o222
            or not os.access(name, os.W_OK, dir_fd=parent, follow_symlinks=False)
        ):
            raise ValueError("Need a regular writable file without links")
        # Opening an image-layer file for writing triggers overlayfs copy-up,
        # which would invalidate our own change check before replacement.
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            if not os.path.samestat(info, os.fstat(fd)) or info.st_size > LIMIT:
                raise ValueError("File changed or exceeds 2 MiB")
            data = source.read(LIMIT + 1)
        if len(data) != info.st_size:
            raise ValueError("File changed while reading")
        python = path.suffix.lower() == ".py"
        updated = revision(data, old, new, python)
        temp = ".datum-" + os.urandom(12).hex()
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(updated)
                os.fchmod(output.fileno(), info.st_mode & 0o777)
            current = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if not os.path.samestat(info, current) or info.st_ctime_ns != current.st_ctime_ns:
                raise ValueError("File changed before replacement")
            os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=parent)
        return "Replaced once." + (" Python syntax passed. Run the program." if python else "")


if __name__ == "__main__":
    try:
        print(edit(Path(sys.argv[1]), sys.argv[2], sys.argv[3]))
    except (ValueError, OSError, SyntaxError, RecursionError) as exc:
        sys.exit(f"Edit failed: {exc}")
