"""Detect missing files, never invent or move them on the model's behalf."""

import json
import posixpath
import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath

import taskbridge

_NAME = r"""(?:[`'"](?P<quoted>[^`'"\n]{1,250}\.[a-z][a-z0-9]{0,9})[`'"]
              |(?P<plain>[\w./+-]{1,250}\.[a-z][a-z0-9]{0,9})(?=$|[\s.,;:)!]))"""
_OUTPUT = re.compile(
    r"""\b(?:(?:create|write|place|save|return|generate|submit|deliver|produce|provide|export|store)\s+
          |(?:deliverable|output(?:\s+file)?)\s*:\s*
          |(?:expected|required)\s+output\s*:?\s+)
        (?:(?:(?:a|an|one|the|your|new|final|single|updated|following|output|revised|standalone
                 |self-contained|python)\s+)*
           (?:file|zip|workbook|package|archive|report|memo|drawings?|results?|output|deliverables?
              |script|program|copy)\s+)?
        (?:(?:called|named|to|at|as|into)\s+)?"""
    + _NAME,
    re.IGNORECASE | re.VERBOSE,
)
_NEXT = re.compile(
    r"(?:(?P<last>(?:\s*,\s*|\s+)and\s+)|\s*,\s*)" + _NAME, re.IGNORECASE | re.VERBOSE
)
_LIST_END = re.compile(r"\s*(?:$|[.;!)](?=\s|$)|(?:using|from|based\s+on)\s+)", re.IGNORECASE)
_DISCRETIONARY = re.compile(
    r"\b(?:not|never|don['’]t|may|optionally|avoid|no\s+need\s+to)[,\s]+(?:also\s+)?$",
    re.IGNORECASE,
)
_DIRECT = re.compile(
    r"(?:\A\s*|[.!?]\s+|\n[ \t]*[-*]\s+)(?:please\s+|you\s+must\s+)?\Z", re.IGNORECASE
)


def project_path(directory: str, path: str) -> str:
    """Compare Linux paths lexically. A task can still have symlinks or other aliases."""
    resolved = posixpath.normpath(posixpath.join(directory, path))
    return resolved[1:] if resolved.startswith("//") else resolved


@dataclass
class ZipRecord:
    """One issue. An explicit staging root needs no size inference."""

    path: str
    sources: dict[str, int | None]
    extended: bool = False

    @classmethod
    def packed(cls, directory: str, path: str, root: str, members: list[str]):
        base = project_path(directory, root)
        return cls(project_path(directory, path), {project_path(base, m): None for m in members})

    @classmethod
    def observed(cls, directory: str, path: str, row: dict, issued: set[str]):
        checks = row.get("checks")
        if row.get("kind") != "zip" or row.get("crc") != "ok" or not isinstance(checks, list):
            return None
        # A ZIP made from absolute paths can store them with the leading slash removed.
        prefix = project_path(directory, ".").rstrip("/") + "/"
        sources: dict[str, int | None] = {}
        for child in checks:
            if not isinstance(child, dict):
                continue
            name, size = child.get("path"), child.get("bytes")
            if (
                not isinstance(name, str)
                or len(name) > 192  # Nested paths longer than this are abbreviated.
                or "/" not in name
                or "\\" in name
                or any(part in ("", ".", "..") for part in name.split("/"))
                or type(size) is not int
                or size < 0
            ):
                continue
            matches = issued.intersection({project_path(directory, name), "/" + name})
            if len(matches) != 1:
                continue
            (source,) = matches
            if not source.startswith(prefix):
                continue
            if source in sources:
                return None
            sources[source] = size
        return cls(path, sources) if sources else None

    def appended(self, source: str, added: int, size: int):
        if source not in self.sources or not added or type(size) is not int:
            return
        previous = size - added
        if previous >= 0 and self.sources[source] in (None, previous):
            self.extended = True


def placement_hint(directory: str, targets: list[str], written: list[str]) -> str:
    if not targets or not written:
        return ""
    required = {project_path(directory, path) for path in targets}
    files = [project_path(directory, path) for path in written]
    pending: dict[str, list[str]] = {}
    for target in required.difference(files):
        pending.setdefault(posixpath.basename(target), []).append(target)
    for path in reversed(files):
        matches = pending.get(posixpath.basename(path))
        if matches and path not in required:
            if len(path) > 256:
                return "Check output locations. A recent write used the same name in another directory."
            if len(matches) > 1:
                return (
                    f"Acknowledged write at {json.dumps(path)}. Multiple candidate paths use "
                    "this name. Check the required locations. Never copy blindly."
                )
            if len(matches[0]) > 256:
                return "Check the required output directory before claiming delivery."
            return (
                f"Acknowledged write at {json.dumps(path)}. Candidate path "
                f"{json.dumps(matches[0])} is spelled differently. Check the required location "
                "before claiming delivery. Respect staging, aliases and originals. Never copy blindly."
            )
    return ""


def _filename(match: re.Match[str]) -> PurePosixPath | None:
    path = PurePosixPath(match["quoted"] or match["plain"])
    if ".." in path.parts or "://" in match[0] or not path.suffix:
        return None
    if (
        match["plain"]
        and "/" not in match["plain"]
        and (
            path.name.lower() in {"e.g", "i.e"}
            or path.suffix.lower() in {".com", ".org", ".net", ".gov", ".edu"}
        )
    ):
        return None
    return path


def _companions(text: str, start: int, first: PurePosixPath) -> list[PurePosixPath]:
    """Require the whole list, including the final 'and', before extending a directive."""
    names = []
    while match := _NEXT.match(text, start):
        name = _filename(match)
        # In "out/a.csv and b.csv", the second directory is ambiguous.
        if name is None or (len(first.parts) > 1 and len(name.parts) == 1):
            return []
        names.append(name)
        start = match.end()
        if match["last"]:
            return names if _LIST_END.match(text, start) else []
    return []


def output_paths(instruction: str) -> list[str]:
    paths = []
    direct = set()
    for match in _OUTPUT.finditer(instruction):
        start = max(0, match.start() - 40)
        if _DISCRETIONARY.search(instruction, start, match.start()):
            continue
        if path := _filename(match):
            direct.add(path)
            paths.append(path)
            if _DIRECT.search(instruction, start, match.start()):
                paths.extend(_companions(instruction, match.end(), path))
    # A later reference may abbreviate an absolute location in the brief.
    absolute = {p for p in paths if p.is_absolute()}
    unique = [
        p
        for p in dict.fromkeys(paths)
        if p.is_absolute() or not any(a.parts[-len(p.parts) :] == p.parts for a in absolute)
    ]
    # Reserve a place for each independent directive before truncating lists.
    if len(unique) > 16:
        preferred = sorted(unique, key=lambda p: p not in direct)[:16]
        unique = [p for p in unique if p in preferred]
    return [str(p) for p in unique]


async def snapshot(session, paths: list[str]) -> dict[str, str | None] | None:
    """Return content digests, an empty string for oversized files and None for absent."""
    if not paths:
        return {}
    # Use the task's coreutils. Keep data local and bound both reads and wall time.
    script = (
        "set -- "
        + shlex.join(paths)
        + r"""
i=0
for p do
    if [[ ! -f $p || ! -s $p || -L $p ]]; then
        echo "$i"
    elif size=$(command -p stat -c %s -- "$p") && (( size <= 67108864 )); then
        d=$(command -p sha256sum < "$p") || exit 2
        echo "$i=${d%% *}"
    else
        echo "$i="
    fi
    i=$((i+1))
done
"""
    )
    try:
        result = await session.exec(script, timeout_sec=12)
    except taskbridge.TaskError:
        return None
    lines = result["output"].splitlines()
    if result["exit_code"] or len(lines) != len(paths):
        return None
    states = {}
    for i, line in enumerate(lines):
        key, sep, value = line.partition("=")
        if key != str(i) or value and not re.fullmatch("[0-9a-f]{64}", value):
            return None
        states[paths[i]] = value if sep else None
    return states


async def delivery_issues(session, paths: list[str], before=None) -> str:
    return path_issues(await snapshot(session, paths), before)


def path_issues(states: dict[str, str | None] | None, before=None) -> str:
    if states is None:
        return "Could not check paths. Confirm the required files exist"
    problems = []
    if missing := [p for p, value in states.items() if value is None]:
        problems.append("Missing, empty, or linked output paths: " + repr(missing))
    if unchanged := [p for p, value in states.items() if value and (before or {}).get(p) == value]:
        problems.append("Unchanged since task start: " + repr(unchanged))
    return ". ".join(problems)
