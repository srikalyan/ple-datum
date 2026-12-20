"""Read-only structural audit. Run in the task container with python3 -I -S.

Only explicitly named regular files are examined. A null verdict means skipped
or incomplete. A true verdict only covers the checks reported for that format.
"""

import csv
import hashlib
import io
import json
import math
import os
import posixpath
import re
import stat
import sys
import warnings
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

MIB = 1 << 20
PACKAGES = {"zip", "xlsx", "docx"}
HEADERS = {"pdf": (b"%PDF-", b"%%EOF"), "ifc": (b"ISO-10303-21;", b"END-ISO-10303-21;")}


class Skipped(Exception):
    """A bound or an unsupported format stopped the check."""


@dataclass
class Budget:
    remaining: int = 32 * MIB
    nested: int = 12

    def charge(self, size):
        if size > min(8 * MIB, self.remaining):
            raise Skipped("size limit for file, member or combined reads")
        self.remaining -= size


def short(value, limit=80):
    return value if len(value) <= limit else value[: limit // 2] + "..." + value[-limit // 2 :]


def sample(items):
    return [short(s, 48) for s in items[:10]]


def read_regular(path, row, budget):
    # Resolve each directory through its own descriptor so parent links are also refused.
    directory, name = os.path.split(path)
    name = name or "."
    with ExitStack() as stack:
        parent = None
        for part in Path(directory).parts:
            parent = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        row["exists"] = True
        if not stat.S_ISREG(info.st_mode):
            raise Skipped("symlink or non-regular file")
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as src:
            current = os.fstat(fd)
            if not os.path.samestat(info, current):
                raise Skipped("file changed during inspection")
            size = row["bytes"] = current.st_size
            if row["kind"] == "pdf" and size > 2048:
                head = src.read(1024)
                src.seek(size - 1024)
                return head + src.read(1024)
            budget.charge(size)
            data = src.read(size + 1)
            if len(data) != size:
                raise Skipped("file size changed during inspection")
            return data


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def finite(number):
    result = float(number)
    if not math.isfinite(result):
        raise ValueError("nonfinite JSON number")
    return result


def check_json(text, row):
    def schema(record):
        return {
            k: "number" if type(v) in (int, float) else type(v).__name__ for k, v in record.items()
        }

    obj = json.loads(
        text, object_pairs_hook=unique_object, parse_constant=finite, parse_float=finite
    )
    row["root"] = type(obj).__name__
    if isinstance(obj, dict):
        row["keys"] = sample(list(obj))
    elif isinstance(obj, list):
        row["rows"] = len(obj)
        if obj and isinstance(obj[0], dict):
            first = schema(obj[0])
            row["keys"] = sample(list(first))
            if any(not isinstance(item, dict) or item.keys() != first.keys() for item in obj):
                row["warnings"].append("inconsistent record keys")
            elif any(schema(item) != first for item in obj):
                row["warnings"].append("inconsistent record value types")
    if obj == [] or obj == {}:
        row["warnings"].append("empty JSON collection")


def check_table(text, row):
    delimiter = "\t" if row["kind"] == "tsv" else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    header = next(reader)
    row.update(columns=sample(header), width=len(header), rows=0)
    names = [s.strip().casefold() for s in header]
    if not names or "" in names:
        row["warnings"].append("blank header")
    if len(set(names)) < len(names):
        row["warnings"].append("duplicate header")
    bad = 0
    for record in reader:
        row["rows"] += 1
        bad += len(record) != len(header)
    if bad:
        row["warnings"].append(f"{bad} rows differ from header width")
    if not row["rows"]:
        row["warnings"].append("header only")


def xml(parts, name, tag):
    if name not in parts:
        raise ValueError(f"missing {name}")
    data = parts[name]
    if len(data) > 4 * MIB or b"<!DOCTYPE" in data.replace(b"\0", b""):
        raise Skipped("large XML part or document type declaration")
    root = ET.fromstring(data)
    if root.tag.rsplit("}", 1)[-1] != tag:
        raise ValueError(f"expected {tag} in {name}")
    return root


DECISION = re.compile(
    r"^\s*review\s*$|(?<![a-z])(?:select(?:ed|ion)?|chosen|preferred|recommended|approv(?:ed|al)|accepted|"
    r"pass(?:ed)?|ok|include[ds]?|required|enabled?|available|verified|eligible|active|"
    r"released|cleared|needed|online|complete|"
    r"reviewed|permitted|compliant|applicable|flag|decision|status|valid|yes|no|y/n)(?![a-z])"
)
MEASURE = re.compile(
    r"[$€£¥]|^\s*[mavlnw]\s*$|[([]\s*(?:[mavlnw]|in)\s*[])]|(?<![a-z])(?:usd|eur|gbp|cad|aud|inr|"
    r"mm|cm|m[23²³]|ft|lf|km|kg|lbs?|kn|kpa|mpa|psi|bar|kv|kw|mw|kwh|mwh|kva|"
    r"gpm|cfm|l/s|l/min|mg/l|[kmg]?hz|°[cf]?|db|rpm|[km]?ω|ohms?|kj|mj|"
    r"ma|ah|ms|lux|n[· ]m)(?![a-z])"
)
QUESTION = re.compile(
    r"[?<>≤≥=]|(?<![a-z])\d|(?<![a-z])(?:over|under|above|below|exceeds?|meets?|within|at least|"
    r"at most|has|is|does|can|check(?:ed)?|confirmed|complies|option|clause|item|"
    r"record(?:ed)?|report|on file|filed|received|attached|submitted|sign.off|"
    r"entered|documented|captured|completed|present|logged|reached)(?![a-z])"
)


def field_text(node):
    """Decode only short literal labels. Exclude pronunciation guides."""
    pieces = node.findall("{*}t") + node.findall("{*}r/{*}t")
    text = "".join(t.text or "" for t in pieces)
    return text.lower() if len(text) <= 160 else None


def field(cell, strings):
    if cell.find("{*}f") is not None:
        return None
    kind = cell.get("t")
    value = cell.findtext("{*}v") or ""
    if kind == "inlineStr":
        text = cell.find("{*}is")
        return field_text(text) if text is not None else None
    if kind == "s":
        if not re.fullmatch("[0-9]{1,7}", value) or int(value) >= len(strings):
            return None
        return strings[int(value)]
    if kind == "b":
        return {"0": "false", "1": "true"}.get(value)
    if kind == "str" and len(value) <= 160:
        return value.lower()
    return "" if not value else None


def fields(row, strings, number):
    """Use explicit addresses. A missing cell must not shift its neighbor."""
    if row.get("r") != str(number) or row.get("hidden") in ("1", "true"):
        return None
    result = {}
    for cell in row.iterfind("{*}c"):
        ref = re.fullmatch("([A-Z]{1,3})([1-9][0-9]{0,6})", cell.get("r", ""))
        if not ref or ref[2] != str(number):
            return None
        col = 0
        for char in ref[1]:
            col = col * 26 + ord(char) - 64
        if col > 16384 or col in result:
            return None
        result[col] = ref[1], field(cell, strings)
    return result


def column_alignment(sheet, root, strings):
    """A clue about stored values in a simple table, never a format verdict."""
    rows = root.find("{*}sheetData")
    if (
        sheet.get("state", "visible") != "visible"
        or rows is None
        or not 4 <= len(rows) <= 10000
        or root.find("{*}mergeCells") is not None
        or any(c.get("hidden") in ("1", "true") for c in root.iterfind("{*}cols/{*}col"))
    ):
        return ""
    number = rows[0].get("r", "")
    if not re.fullmatch("[1-9][0-9]{0,6}", number) or int(number) + len(rows) - 1 > 1048576:
        return ""
    start = int(number)
    header = fields(rows[0], strings, start)
    if not header:
        return ""
    candidates = {
        i
        for i, (_, label) in header.items()
        if label
        and MEASURE.search(label)
        and not QUESTION.search(label)
        and not DECISION.search(label)
        and (neighbor := header.get(i + 1, ("", ""))[1])
        and DECISION.search(neighbor)
        and not re.search(r"notes?|comments?|remarks?|date|reason", neighbor)
    }
    if not candidates:
        return ""
    # Keep the longest consecutive run, preferring the leftmost on ties.
    spans = {}
    longest, column, end = 0, 0, 0
    for n, row in enumerate(rows[1:], start + 1):
        cells = fields(row, strings, n)
        if cells is None:
            return ""
        current = {}
        for i in candidates & cells.keys():
            flag = (cells[i][1] or "").strip()
            if flag not in {"yes", "no", "y", "n", "true", "false"}:
                continue
            if cells.get(i + 1, ("", ""))[1] != "":
                continue
            length, clear = spans.get(i, (0, False))
            # Repeated N alone can be a unit or direction.
            length += 1
            clear = clear or flag != "n"
            current[i] = length, clear
            if clear and (length, -i) > (longest, -column):
                longest, column, end = length, i, n
        spans = current
    if longest < 3:
        return ""
    col, following = header[column][0], header[column + 1][0]
    address = f"{short(sheet.get('name', ''), 40)}!{col}{end - longest + 1}:{col}{end}"
    return f"{address} has {longest} flags under a unit label beside blank {following}. Check column alignment."


def shared_labels(parts, links):
    """Optional literal text for the advisory. Do not guess between competing sources."""
    refs = [link for link in links if link.get("Type", "").endswith("/sharedStrings")]
    if len(refs) != 1 or refs[0].get("TargetMode", "Internal") != "Internal":
        return []
    target = refs[0].get("Target", "")
    path = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
    if path not in parts:
        return []
    try:
        shared = xml(parts, path, "sst")
        return [field_text(x) for x in shared.iterfind("{*}si")]
    except (Skipped, ET.ParseError, ValueError, LookupError):
        return []


def check_office(parts, row):
    xml(parts, "[Content_Types].xml", "Types")
    rels = xml(parts, "_rels/.rels", "Relationships")
    main = "word/document.xml" if row["kind"] == "docx" else "xl/workbook.xml"
    if not any(
        rel.get("Type", "").endswith("/officeDocument")
        and rel.get("Target", "").lstrip("/") == main
        for rel in rels
    ):
        raise ValueError("missing main document relationship")
    if row["kind"] == "docx":
        body = xml(parts, main, "document").find("{*}body")
        if body is None:
            raise ValueError("missing document body")
        row.update(paragraphs=len(body.findall(".//{*}p")), tables=len(body.findall(".//{*}tbl")))
        if not any(
            char.isprintable() and char not in " \ufffd"
            for t in body.iterfind(".//{*}t")
            for char in t.text or ""
        ):
            row["warnings"].append("no visible body text found")
        return

    sheets = xml(parts, main, "workbook").findall("{*}sheets/{*}sheet")
    if not sheets:
        raise ValueError("missing sheets")
    links = xml(parts, "xl/_rels/workbook.xml.rels", "Relationships")
    targets = {link.get("Id"): link.get("Target", "") for link in links}
    row.update(sheets=sample([s.get("name", "") for s in sheets]), formulas=0, uncached=0, errors=0)
    strings = shared_labels(parts, links)
    seen = set()
    for sheet in sheets:
        rid = next((v for k, v in sheet.items() if k.endswith("}id")), "")
        path = posixpath.normpath(posixpath.join("xl", targets.get(rid, ""))).lstrip("/")
        if not rid or path not in parts or path in seen:
            raise ValueError(f"missing or duplicate sheet target {path}")
        seen.add(path)
        if path.startswith("xl/chartsheets/"):
            xml(parts, path, "chartsheet")
            continue
        root = xml(parts, path, "worksheet")
        if "alignment" not in row and (hint := column_alignment(sheet, root, strings)):
            row["alignment"] = hint
        for cell in root.iterfind(".//{*}c"):
            if cell.find("{*}f") is not None:
                row["formulas"] += 1
                if not (cell.findtext("{*}v") or "").strip():
                    if not row["uncached"]:
                        row["warnings"].append(
                            f"no cached result at {sheet.get('name')}!{cell.get('r')}"
                        )
                    row["uncached"] += 1
            if cell.get("t") == "e":
                if not row["errors"]:
                    row["warnings"].append(f"error cell at {sheet.get('name')}!{cell.get('r')}")
                row["errors"] += 1


def check_package(data, row, budget, depth):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        row.update(members=len(entries), names=sample(z.namelist()), crc="unchecked")
        if len(entries) > 512 or depth > 2:
            raise Skipped("member count or nesting limit")
        if not any(not item.is_dir() for item in entries):
            raise ValueError("empty archive")
        seen = set()
        for info in entries:
            name = info.orig_filename
            if name.casefold() in seen:
                row["warnings"].append(f"duplicate member {short(name)}")
            seen.add(name.casefold())
            if (
                PureWindowsPath(name).anchor
                or "\\" in name
                or "\x00" in name
                or any(s in ("", ".", "..") for s in name.removesuffix("/").split("/"))
            ):
                row["warnings"].append(f"unsafe member path {short(name)}")
            if stat.S_ISLNK(info.external_attr >> 16):
                row["warnings"].append(f"symlink member {short(name)}")
        if row["warnings"]:
            row["valid"] = False
            return
        parts = {}
        for info in entries:
            if info.flag_bits & 1 or info.compress_type not in (
                zipfile.ZIP_STORED,
                zipfile.ZIP_DEFLATED,
            ):
                raise Skipped("encrypted or unsupported member compression")
            budget.charge(info.file_size)
            with z.open(info) as src:
                payload = src.read(info.file_size + 1)
            if len(payload) != info.file_size:
                raise ValueError("incorrect member size")
            if not info.is_dir():
                parts[info.filename] = payload
        row["crc"] = "ok"
    if row["kind"] != "zip":
        check_office(parts, row)
        return
    row["checks"] = []
    for name, payload in parts.items():
        if not budget.nested:
            row["warnings"].append("remaining member contents unchecked")
            if row["valid"]:
                row["valid"] = None
            break
        budget.nested -= 1
        child = inspect(name, budget, payload, depth + 1)
        row["checks"].append(child)
        if hint := child.pop("alignment", None):
            row.setdefault("alignment", f"{short(name, 48)} — {hint}")
        if child["valid"] is False or row["valid"] is True:
            row["valid"] = child["valid"]
        if child["warnings"]:
            row["warnings"].append(f"{short(name)} — {child['warnings'][0]}")


def check_ifc(data, row):
    """Count ordinary IFC STEP records. Ignore quoted values and block comments."""
    row["scope"] = "header, STEP counts and references only. Check schema and geometry separately."
    # A doubled apostrophe splits a literal into adjacent segments, both skipped.
    tokens = re.compile(
        rb"'[^']*'|/\*.*?\*/|#([0-9]+)(?:\s*=\s*(IFC[A-Z0-9_]{1,80})\s*\()?|('|/\*|=)",
        re.IGNORECASE | re.DOTALL,
    )
    defined, referenced, counts = set(), set(), Counter()
    for item in tokens.finditer(data):
        if item[3] == b"=":
            raise Skipped("unsupported STEP assignment")
        if item[3]:
            raise Skipped("unterminated STEP string or comment")
        if not item[1]:
            continue
        number = int(item[1])
        if not item[2]:
            referenced.add(number)
        elif number in defined:
            raise ValueError(f"duplicate STEP identifier #{number}")
        else:
            defined.add(number)
            counts[item[2].decode("ascii").upper()] += 1
        if len(defined) + len(referenced) > 500_000:
            raise Skipped("STEP record budget exceeded")
    if not defined:
        raise ValueError("no entities found in IFC data")
    # Keep uncommon spatial classes visible even in models with many primitives.
    row["entities"] = len(defined)
    row["counts"] = dict(counts.most_common(24))
    for name in (
        "IFCPROJECT",
        "IFCSITE",
        "IFCBUILDING",
        "IFCBUILDINGSTOREY",
        "IFCSPACE",
        "IFCPRODUCTDEFINITIONSHAPE",
        "IFCSHAPEREPRESENTATION",
        "IFCUNITASSIGNMENT",
        "IFCRELCONTAINEDINSPATIALSTRUCTURE",
        "IFCRELAGGREGATES",
    ):
        if name in counts:
            row["counts"][name] = counts[name]
    row["other_classes"] = len(counts) - len(row["counts"])
    if missing := referenced - defined:
        raise ValueError(f"{len(missing)} unresolved STEP references including #{min(missing)}")
    if "IFCSHAPEREPRESENTATION" not in counts:
        row["warnings"].append("No IfcShapeRepresentation. Check whether shapes are required.")


def check_contents(data, row, budget, depth):
    kind = row["kind"]
    if not data:
        raise ValueError("empty file")
    if kind in PACKAGES:
        check_package(data, row, budget, depth)
    elif kind in HEADERS:
        row["scope"] = "header and trailer only"
        start, end = HEADERS[kind]
        if not data[:1024].lstrip().startswith(start) or end not in data[-1024:]:
            raise ValueError("missing header or trailer")
        if kind == "ifc":
            check_ifc(data, row)
    else:
        if b"\0" in data:
            raise Skipped("binary content")
        if kind in ("json", "py") and len(data) > 2 * MIB:
            raise Skipped("parse size limit")
        text = data.decode("utf-8-sig")
        if not text.strip():
            raise ValueError("blank file")
        if kind == "json":
            check_json(text, row)
        elif kind in ("csv", "tsv"):
            check_table(text, row)
        else:
            row["lines"] = text.count("\n") + int(not text.endswith("\n"))
            if kind == "py":
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", SyntaxWarning)
                    compile(text, "<submission>", "exec")
                row["scope"] = "syntax only"
            else:
                row["scope"] = "text only"


def inspect(path, budget, data=None, depth=0, *, identity=False):
    kind = Path(path).suffix[1:].lower() or "text"
    row: dict = {
        # Top-level paths identify the exact files in structural review references.
        "path": short(path, 192) if depth else str(path),
        "kind": short(kind),
        "exists": None,
        "valid": True,
        "warnings": [],
    }
    try:
        if data is None:
            data = read_regular(path, row, budget)
            # The reader can sample a PDF without loading the whole document.
            if identity and len(data) == row["bytes"]:
                row["sha256"] = hashlib.sha256(data).hexdigest()
        else:
            row.update(exists=True, bytes=len(data))
        check_contents(data, row, budget, depth)
    except FileNotFoundError:
        row.update(exists=False, valid=False, warnings=["missing file"])
    except (Skipped, OSError, RuntimeError, LookupError) as exc:
        row["valid"] = None
        row["warnings"].append(short(str(exc)))
    except SyntaxError as exc:
        row["valid"] = False
        row["warnings"].append(short(exc.msg, 120))
        row["syntax"] = {
            "line": exc.lineno,
            "column": exc.offset,
            "text": short((exc.text or "").rstrip("\r\n"), 240),
        }
    except (
        ValueError,
        csv.Error,
        zipfile.BadZipFile,
        zlib.error,
        ET.ParseError,
    ) as exc:
        row["valid"] = False
        row["warnings"].append(short(str(exc)))
    if row["valid"] is not True:
        row.pop("alignment", None)
    row["warnings"] = [short(message, 128) for message in row["warnings"][:6]]
    return row


def report(paths, *, identity=False):
    budget = Budget()
    rows = []
    identities = []
    for path in paths[:24]:
        row = inspect(path, budget, identity=identity)
        digest = row.pop("sha256", None)
        if len(json.dumps(row)) > 8000:
            row.pop("checks", None)
            row["warnings"].append("member details omitted for length")
        if len(json.dumps(rows + [row])) > 16300:
            break
        rows.append(row)
        if digest:
            identities.append((row, digest))
    # Cache hints must never displace a file or truncate member checks.
    for row, digest in identities:
        row["sha256"] = digest
        if len(json.dumps(rows)) > 16300:
            del row["sha256"]
            break
    return json.dumps({"files": rows, "omitted": len(paths) - len(rows)}, separators=(",", ":"))


if __name__ == "__main__":
    paths = sys.argv[1:]
    identity = paths[:1] == ["--identity"]
    if identity or paths[:1] == ["--"]:
        paths = paths[1:]
    if not paths:
        sys.exit("usage: inspect_files.py [--identity | --] PATH [PATH ...]")
    print(report(paths, identity=identity))
