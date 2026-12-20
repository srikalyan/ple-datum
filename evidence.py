"""Find cited passages in task documents without executing or modifying them."""

import contextlib
import io
import json
import math
import re
import stat
import sys
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections.abc import Iterator
from itertools import chain, pairwise

_READ_ERRORS = (
    ValueError,
    RuntimeError,
    OSError,
    LookupError,
    ET.ParseError,
    zipfile.BadZipFile,
    zlib.error,
)

SPEC: dict = {
    "name": "evidence",
    "description": (
        "Read 1-8 named sources (10 MB each). Optional case-insensitive literal query finds "
        "matching content and returns it with locators. Inclusive ranges are 1-based, e.g. "
        "plan.pdf#2-4 pages, notes.txt#5-9 lines, memo.docx#2-5 body blocks, "
        "loads.xlsx#Live loads!4-8 rows or loads.xlsx#Live loads! all rows in that sheet. "
        "Word notes use internal IDs and physical table cells. Check revisions and layout. "
        "XLSX numbers are stored values. For units, percentages and dates use formats=true "
        "on short ranges. Search one cell, address or cache value at a time. In XLSX cells "
        "pipes display as \\u007c and backslashes as \\u005c. Search original characters. "
        "Check printed results and XML such as loads.xlsx::xl/styles.xml. "
        "CSV uses physical lines. A quoted field can span several lines. "
        "Address a ZIP member as pack.zip::path/plan.pdf#2. Cached values may be stale. "
        "Check layout or scans with view. Offset and limit count characters."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "paths": {"type": "array", "items": {"type": "string"}},
            "query": {"type": "string"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
            "comments": {
                "type": "boolean",
                "description": (
                    "PDF only. Search sticky notes instead of page text. Stored boxes use view "
                    "coordinates. Check replies and authority. View the page for a review reference."
                ),
            },
            "formats": {
                "type": "boolean",
                "description": (
                    "XLSX only. Show date system and direct numeric cell formats as "
                    "address:[numFmtId,code]. Null means unknown or implicit. "
                    "Labels are untrusted metadata. Verify inheritance, rules and layout."
                ),
            },
        },
        "required": ["paths"],
    },
}


def _address(ref):
    """Split the optional range only when it has the documented syntax."""
    # Tab names may themselves contain '#' and '!'.
    tab = re.fullmatch(r"(.+?\.xlsx)#([^/:]*!.*)", ref, re.IGNORECASE)
    if tab:
        name, suffix = tab.groups()
    else:
        name, mark, suffix = ref.rpartition("#")
        if not mark or not re.fullmatch(r"\d+(-\d+)?", suffix):
            name, suffix = ref, ""
    sheet, _, span = suffix.rpartition("!")
    start, _, end = span.partition("-")
    first, last = (int(start), int(end or start)) if start else (1, sys.maxsize)
    if not 1 <= first <= last:
        raise ValueError("Use inclusive ranges such as #3-7")
    path, _, member = name.partition("::")
    return path, member, sheet, first, last


async def evidence(
    session,
    paths: list[str],
    query: str = "",
    offset: int = 0,
    limit: int = 12000,
    *,
    formats: bool = False,
    comments: bool = False,
    seen: list[str] | None = None,
) -> str:
    """Send only the requested task bytes to a bounded, isolated local reader."""
    import asyncio

    import taskbridge

    if (
        not isinstance(paths, list)
        or not 1 <= len(paths) <= 8
        or not all(isinstance(p, str) and 0 < len(p) <= 1024 and p.isprintable() for p in paths)
    ):
        raise ValueError("Specify 1-8 file paths")
    if not isinstance(query, str) or len(query) > 240:
        raise ValueError("Use a literal query up to 240 characters")
    if type(offset) is not int or not 0 <= offset <= sys.maxsize:
        raise ValueError("Use a nonnegative character offset")
    if type(limit) is not int or not 64 <= limit <= 20_000:
        raise ValueError("Use a limit from 64 to 20000 characters")
    # Workspace forwards the original JSON values, including malformed options.
    switches: dict[str, object] = {"formats": formats, "comments": comments}
    for key, value in switches.items():
        if not isinstance(value, bool):
            raise TypeError(f"{key} must be a boolean")

    sizes = {}
    files = []
    remaining = 24_000_000
    for path in dict.fromkeys(_address(ref)[0] for ref in paths):
        try:
            data = await session.read_file(path)
        except taskbridge.TaskError as error:
            sizes[path] = str(error)[:240]
            continue
        if len(data) > min(10_000_000, remaining):
            sizes[path] = "Read limit exceeded (10 MB per file, 24 MB combined)"
            continue
        sizes[path] = len(data)
        files.append(data)
        remaining -= len(data)

    header = json.dumps([paths, query, offset, limit, sizes, formats, comments]).encode() + b"\n"
    worker = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-B",
        __file__,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={},
    )
    try:
        async with asyncio.timeout(15):
            output, _ = await worker.communicate(b"".join([header, *files]))
    except TimeoutError as error:
        raise ValueError("Evidence read timed out. Narrow the requested ranges.") from error
    finally:
        if worker.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                worker.kill()
            await worker.communicate()
    if worker.returncode:
        raise ValueError("Could not decode sources within resource limits. Try one file.")
    text, sources = json.loads(output)
    if seen is not None:
        seen.extend(sources)
    return text


class _Package(zipfile.ZipFile):
    """Read selected members in memory, never extracting the package to disk."""

    remaining = 48 << 20

    def part(self, name):
        if len(self.infolist()) > 8192:
            raise ValueError("Too many ZIP members")
        entries = [item for item in self.infolist() if item.filename == name]
        if len(entries) != 1:
            raise ValueError("Missing or duplicate ZIP member")
        item = entries[0]
        if (
            set(name.split("/")) & {"", ".", ".."}
            or "\\" in name
            or ":" in name
            or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
            or item.flag_bits & 1
        ):
            raise ValueError("Unsafe ZIP member")
        if item.file_size > min(self.remaining, 16 << 20):
            raise ValueError("Expansion limit exceeded (16 MiB per member, 48 MiB per package)")
        self.remaining -= item.file_size
        with self.open(item) as stream:
            data = stream.read(item.file_size + 1)
        if len(data) != item.file_size:
            raise ValueError("ZIP size mismatch")
        return data

    def xml(self, name):
        data = self.part(name)
        if b"<!DOCTYPE" in data.replace(b"\0", b""):
            raise ValueError("XML document types are unsupported")
        return ET.fromstring(data)


_BREAKS = str.maketrans({s: " " for s in "\r\n\x85\u2028\u2029"})
_WORD_RELATIONS = {
    "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
    "{http://purl.oclc.org/ooxml/wordprocessingml/main}": "http://purl.oclc.org/ooxml/officeDocument/relationships/",
}
_MATH = (
    "{http://schemas.openxmlformats.org/officeDocument/2006/math}",
    "{http://purl.oclc.org/ooxml/officeDocument/math}",
)


def _math_integer(part, ns, word_ns):
    if len(part) != 1 or part[0].tag != ns + "r":
        return None
    run = part[0]
    if len(run) == 2 and run[0].tag == word_ns + "rPr":
        # LibreOffice writes a font selection even for an otherwise plain digit.
        if any(p.tag != word_ns + "rFonts" or len(p) for p in run[0]):
            return None
    elif len(run) != 1:
        return None
    text = run[-1]
    if text.tag != ns + "t" or len(text) or not re.fullmatch("[0-9]+", text.text or ""):
        return None
    return text.text


def _word_fraction(node, word_ns):
    """Transcribe a single Office Math fraction with two literal integer runs."""
    ns = node.tag.partition("}")[0] + "}"
    if node.tag == ns + "oMathPara" and len(node) == 1:
        node = node[0]
    if node.tag != ns + "oMath" or len(node) != 1 or node[0].tag != ns + "f":
        return None
    terms = list(node[0])
    if terms and terms[0].tag == ns + "fPr":
        props = terms.pop(0)
        if len(props):
            kind = props[0]
            if len(props) != 1 or kind.tag != ns + "type" or len(kind):
                return None
            if kind.attrib.keys() - {ns + "val"} or kind.get(ns + "val", "bar") not in {
                "bar",
                "lin",
                "skw",
            }:
                return None
    if [part.tag for part in terms] != [ns + "num", ns + "den"]:
        return None
    for item in node.iter():
        if (item.tail or "").strip() or (item.tag != ns + "t" and (item.text or "").strip()):
            return None
    top, bottom = (_math_integer(p, ns, word_ns) for p in terms)
    return f"{top}/{bottom}" if top and bottom else None


def _word_content(node, ns):
    """Read surviving runs. Keep revision warnings separate from extracted text."""
    removed = {ns + "del", ns + "moveFrom"}
    run, hyphen = ns + "r", ns + "noBreakHyphen"
    stack = [(node, False)]
    while stack:
        item, in_run = stack.pop()
        if item.tag in removed or (item.tag == hyphen and not in_run):
            continue
        yield item
        if item.tag.startswith(_MATH):
            continue
        parent_is_run = item.tag == run
        stack.extend((child, parent_is_run) for child in reversed(item))


def _separate_fraction(text, start, end):
    """Check neighbours after joining runs so a split decimal stays ambiguous."""
    left = text[start - 1] if start else " "
    right = text[end] if end < len(text) else " "
    if not (left.isspace() or left in "([{:="):
        return False
    if right in ".,":
        return end + 1 == len(text) or text[end + 1].isspace() or text[end + 1] in ")]}"
    return right.isspace() or right in ")]}:;\"'″′"


def _mark_reasons(props, ns):
    reasons = set()
    for mark in props.iterfind(ns + "rPr/*"):
        if mark.tag in {ns + "del", ns + "moveFrom"}:
            reasons.add("revision")
        if mark.tag in {ns + "vanish", ns + "specVanish"} and mark.get(ns + "val") not in {
            "0",
            "false",
            "off",
        }:
            reasons.add("hidden")
    return reasons


_WORD_OBJECTS = {
    "AlternateContent",
    "sym",
    "drawing",
    "object",
    "pict",
    "pgNum",
    "dayShort",
    "dayLong",
    "monthShort",
    "monthLong",
    "yearShort",
    "yearLong",
}


def _text(node, word_ns=None):
    word = word_ns in _WORD_RELATIONS
    elements = _word_content(node, word_ns) if word else node.iter()
    parts = []
    ranges = []
    ambiguous = False
    marks = set()
    size = 0
    for element in elements:
        tag = element.tag.split("}")[-1]
        if word:
            if element.tag == word_ns + "oMath" and not len(element):
                # A paragraph mark property in WordprocessingML, not an equation.
                continue
            if tag in _WORD_OBJECTS or (tag == "pPr" and _mark_reasons(element, word_ns)):
                ambiguous = True
            if tag in {"footnoteRef", "endnoteRef", "footnoteReference", "endnoteReference"}:
                marks.add(size)
        if word_ns is not None and (tag in {"oMath", "oMathPara"} or element.tag.startswith(_MATH)):
            piece = (
                _word_fraction(element, word_ns) if word and element.tag.startswith(_MATH) else None
            )
            if piece is None:
                return None
            ranges.append((size, size + len(piece)))
        elif tag == "t":
            piece = (element.text or "").translate(_BREAKS)
        elif word and element.tag == word_ns + "noBreakHyphen":
            # Preserve the explicit hyphen in plain text even without a line break.
            piece = "-"
        elif tag == "ptab" or (tag == "tab" and not element.attrib):
            # Run tabs carry text position. Paragraph tab stops carry attributes.
            piece = "\t"
        elif parts and tag in {"p", "br", "cr", "Choice", "Fallback"}:
            piece = " "
        else:
            continue
        parts.append(piece)
        size += len(piece)
    text = "".join(parts)
    for start, end in ranges:
        if ambiguous or start in marks or end in marks or not _separate_fraction(text, start, end):
            return None
    return text


def _note_id(node, ns):
    value = node.get(ns + "id", "")
    return int(value) if re.fullmatch(r"\+?[0-9]{1,10}", value) else None


def _word_flags(node):
    """Report direct properties and revisions. Never guess the final display."""
    flags = set()
    for child in node.iter():
        tag = child.tag.split("}")[-1]
        if tag == "AlternateContent":
            flags.add("alternate")
        elif tag in {"del", "ins", "moveFrom", "moveTo"}:
            flags.add("revision")
        elif tag == "pPr" and (ns := child.tag.removesuffix(tag)) in _WORD_RELATIONS:
            flags.update(_mark_reasons(child, ns))
        elif tag == "r":
            for prop in child.iterfind("{*}rPr/*"):
                attr = prop.tag.split("}")[-1]
                if attr in {"strike", "dstrike", "vanish"}:
                    val = prop.get(prop.tag.removesuffix(attr) + "val", "1")
                    if val not in {"0", "false", "off"}:
                        flags.add(attr)
    return sorted(flags)


def _word_notes(archive, ns, kind):
    """Read a unique internal part. Footnotes and endnotes have independent IDs."""
    rels = archive.xml("word/_rels/document.xml.rels")
    relation = _WORD_RELATIONS[ns] + kind + "s"
    (rel,) = [r for r in rels.findall("{*}Relationship") if r.get("Type") == relation]
    if rel.get("TargetMode", "Internal") != "Internal":
        return {}
    target = rel.get("Target", "")
    path = target[1:] if target.startswith("/") else "word/" + target
    root = archive.xml(path)
    if root.tag != ns + kind + "s":
        return {}
    notes = {}
    for note in root.findall(ns + kind):
        number = _note_id(note, ns)
        if number is None:
            continue
        unique = number not in notes and note.get(ns + "type", "normal") == "normal"
        notes[number] = _text(note, ns) if unique and not _word_flags(note) else ""
    return notes


def _unwrapped(nodes) -> Iterator[ET.Element]:
    """Walk through Word content controls without descending into nested tables."""
    stack = list(reversed(nodes))
    while stack:
        node = stack.pop()
        tag = node.tag.split("}")[-1]
        if tag == "sdt":
            stack.extend(reversed(node.findall("{*}sdtContent")))
        elif tag in {"sdtContent", "customXml"}:
            stack.extend(reversed(node))
        elif tag != "customXmlPr":
            yield node


def _word_blocks(container, ns):
    """Range markers occupy physical positions without breaking the printed line."""
    markers = {
        ns + name for name in ("bookmarkStart", "bookmarkEnd", "proofErr", "permStart", "permEnd")
    }
    for node in _unwrapped(container):
        if node.tag in markers or (
            node.tag.startswith(ns) and node.tag.endswith(("RangeStart", "RangeEnd"))
        ):
            continue
        yield node


def _boundary_reasons(body, ns):
    """Index each join once, even when a query selects only the last paragraph."""
    joined = {}
    if ns not in _WORD_RELATIONS:
        return joined
    removed = {ns + "pPr", ns + "del", ns + "moveFrom"}
    group = []
    reasons = set()
    # The closing body ends the final group, even without a section break.
    for left, right in pairwise(chain(_word_blocks(body, ns), [body])):
        if left.tag == right.tag == ns + "p":
            props = left.find(ns + "pPr")
            if props is not None and (marks := _mark_reasons(props, ns)):
                group.append(left)
                reasons.update(marks)
                continue
        if group:
            group.append(left)
            # A wholly deleted paragraph cannot supply a second live value.
            if sum(any(c.tag not in removed for c in _word_blocks(p, ns)) for p in group) > 1:
                joined.update(dict.fromkeys(group, frozenset(reasons)))
            group.clear()
            reasons.clear()
    return joined


def _boundary_message(reasons):
    return f"unresolved paragraph boundary ({', '.join(sorted(reasons))}). Check the original Word file."


def _word_rows(block, number):
    parts = list(_unwrapped([block]))
    for i, part in enumerate(parts, 1):
        label = f"B{number}" + (f".{i}" if len(parts) > 1 else "")
        if part.tag.split("}")[-1] == "tbl":
            rows = (node for node in _unwrapped(part) if node.tag.split("}")[-1] == "tr")
            for r, row in enumerate(rows, 1):
                cells = [node for node in _unwrapped(row) if node.tag.split("}")[-1] == "tc"]
                yield f"{label} R{r}", row, cells
        else:
            yield label, part, [part]


class _WordNotes:
    def __init__(self, archive, ns):
        self.archive = archive
        self.ns = ns
        self.kinds = {ns + k + "Reference": k for k in ("footnote", "endnote")}
        self.notes = {}
        self.references = 256
        self.remaining = 1 << 20

    def read(self, kind, key):
        if kind not in self.notes:
            try:
                self.notes[kind] = _word_notes(self.archive, self.ns, kind)
            except _READ_ERRORS:
                self.notes[kind] = {}
        content = self.notes[kind].get(key) or ""
        self.references -= 1
        self.remaining -= len(content)
        if self.references < 0 or self.remaining < 0:
            raise ValueError(f"Word {kind} limit. Narrow the block range.")
        return content

    def records(self, label, row, cells, flags):
        fields = []
        anchors = [f" [{flag}]" for flag in flags]
        linked = []
        for i, cell in enumerate(cells):
            location = "" if cell is row else f"C{i + 1} "
            value = _text(cell, self.ns)
            if value is None:
                yield None, f"{label} {location}unresolved equation. Check the original Word file."
            if flags and cell is not row and (joins := _boundary_reasons(cell, self.ns)):
                value = None
                reasons = set().union(*joins.values())
                yield None, f"{label} {location}{_boundary_message(reasons)}"
            fields.append(value or "")
            marks = [m for m in cell.iter() if m.tag in self.kinds]
            if not marks:
                continue
            marked = (
                value is None
                or "revision" in flags
                or "alternate" in flags
                or (flags and _word_flags(cell))
            )
            for mark in marks:
                kind = self.kinds[mark.tag]
                key = _note_id(mark, self.ns)
                tag = f"{location}{kind} id={key if key is not None else '?'}"
                anchors.append(f" [{tag}]")
                content = self.read(kind, key)
                if value is not None and first_visible(value) is None:
                    linked.append((None, f"{label} {tag} blank anchor"))
                if marked or first_visible(content) is None:
                    reason = "marked layout" if marked else "missing, marked or unreadable note"
                    linked.append((None, f"{label} {tag} unresolved ({reason})"))
                else:
                    linked.append((f"{label} {tag}", content))
        if any(first_visible(field) is not None for field in fields):
            yield label + "".join(anchors), fields
        yield from linked


def _docx(archive, first, last):
    body = archive.xml("word/document.xml").find("{*}body")
    if body is None:
        raise ValueError("Missing document body")
    notes = _WordNotes(archive, body.tag.removesuffix("body"))
    boundaries = _boundary_reasons(body, notes.ns)
    warned = False
    for number, block in enumerate(body, 1):
        if number > last:
            break
        if number < first:
            continue
        flags = [] if block in boundaries else _word_flags(block)
        if flags and not warned:
            yield (
                None,
                (
                    f"B{number} {', '.join(flags)} markup. Text can differ from display. "
                    "Check word/document.xml and styles."
                ),
            )
            warned = True
        for label, row, cells in _word_rows(block, number):
            if row in boundaries:
                yield None, f"{label} {_boundary_message(boundaries[row])}"
                continue
            local = _word_flags(row) if flags and row is not block else flags
            yield from notes.records(label, row, cells, local)


_SHEET_ESCAPE = _BREAKS | str.maketrans({"\\": r"\u005c", "|": r"\u007c"})
_ESCAPED_DELIMITER = re.compile(r"\\u00(?:5c|7c)")


def _sheet_text(text):
    """Keep one displayed row per record and preserve literal separator boundaries."""
    return text.translate(_SHEET_ESCAPE)


def _sheet_pieces(source, value):
    """Even a page beginning halfway through an escape must show real content for credit."""
    text = _sheet_text(value)
    start = 0
    for escape in _ESCAPED_DELIMITER.finditer(text):
        yield source, text[start : escape.start()]
        yield None, escape[0]
        start = escape.end()
    yield source, text[start:]


class _Cell:
    """Addresses are searchable. Only actual values and expressions support a citation."""

    def __init__(self, address, value, formula):
        self.prefix = address + "="
        self.value = value
        self.formula = formula
        self.citable = True

    def matches(self, needle):
        if not needle:
            return True
        expression = self.value if self.formula is None else (self.formula.text or "")
        return needle in (self.prefix + expression).casefold() or needle in self.value.casefold()

    def pieces(self, source):
        if not self.citable:
            source = None
        yield None, self.prefix
        f = self.formula
        if f is None:
            yield from _sheet_pieces(source, self.value)
            return
        if f.text:
            yield from _sheet_pieces(source, f.text)
        else:
            yield None, _sheet_text(f"[{f.get('t', 'formula')} {f.get('si', '')}]")
        yield None, " [cached="
        if self.value:
            yield from _sheet_pieces(source, self.value)
        else:
            yield None, "missing"
        yield None, "]"


def _cell(cell, strings, address):
    kind = cell.get("t")
    value = cell.findtext("{*}v") or ""
    if kind == "inlineStr":
        value = _text(cell)
    elif kind == "s" and value:
        if not value.isdecimal() or int(value) >= len(strings):
            raise ValueError("Invalid shared string index")
        value = strings[int(value)]
    elif kind == "b" and value in ("0", "1"):
        value = "TRUE" if value == "1" else "FALSE"
    formula = cell.find("{*}f")
    return _Cell(address, value, formula) if value or formula is not None else None


def _column(number):
    name = ""
    while number:
        number, digit = divmod(number - 1, 26)
        name = chr(65 + digit) + name
    return name


def _coordinate(address):
    """One-based column and row. A malformed reference falls outside both axes."""
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
    if not match:
        return 0, 0
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - 64
    return column, int(match[2])


def _cells(row, number, strings, numeric=None):
    previous = 0
    for cell in row.iterfind("{*}c"):
        address = cell.get("r")
        if address is None:
            column = previous + 1
            address = f"{_column(column)}{number}"
        else:
            column, actual = _coordinate(address)
            if actual != number:
                raise ValueError(f"Inconsistent cell address on row {number}")
        if not previous < column <= 16384:
            raise ValueError(f"Invalid column sequence on row {number}")
        previous = column
        value = _cell(cell, strings, address)
        if value is None:
            continue
        if numeric is not None and len(numeric) <= 8 and cell.get("t", "n") == "n":
            numeric[address] = _index(cell.get("s"))
        yield value


def _hidden_columns(xml):
    """Summarize explicit visibility on every row, including filtered lookups."""
    unclear = " [check column visibility in source]"
    ranges: list[tuple[int, int]] = []
    previous = 0
    for col in xml.iterfind("{*}cols/{*}col"):
        try:
            start, end = int(col.get("min", "")), int(col.get("max", ""))
        except ValueError:
            return unclear
        if not previous < start <= end <= 16384:
            return unclear
        previous = end
        hidden = col.get("hidden", "0")
        if hidden in {"false", "0"}:
            try:
                width = float(col.get("width", "1"))
            except ValueError:
                return unclear
            if width <= 0 or not math.isfinite(width):
                return unclear
            continue
        if hidden not in {"true", "1"}:
            return unclear
        if ranges and start == ranges[-1][1] + 1:
            start = ranges.pop()[0]
        ranges.append((start, end))
        if len(ranges) > 12:
            return unclear
    labels = [_column(a) if a == b else f"{_column(a)}:{_column(b)}" for a, b in ranges]
    return f" [hidden columns {','.join(labels)}]" if labels else ""


_PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_SHEET_RELATIONS = {
    "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/",
    "{http://purl.oclc.org/ooxml/spreadsheetml/main}": "http://purl.oclc.org/ooxml/officeDocument/relationships/",
}


def _index(value):
    return int(value) if value and re.fullmatch(r"[0-9]{1,10}", value) else None


def _number_formats(archive, book, rels):
    """Return the actual cellXfs order. Never infer a style from a familiar filename."""
    ns = book.tag.removesuffix("workbook")
    relation = _SHEET_RELATIONS[ns] + "styles"
    (link,) = [r for r in rels if r.get("Type") == relation]
    if rels.tag != _PACKAGE_REL + "Relationships" or link.tag != _PACKAGE_REL + "Relationship":
        raise ValueError("Unexpected relationship table")
    if not link.get("Id") or sum(r.get("Id") == link.get("Id") for r in rels) != 1:
        raise ValueError("Ambiguous style relationship")
    if link.get("TargetMode", "Internal") != "Internal":
        raise ValueError("External styles")
    target = link.get("Target", "")
    path = target[1:] if target.startswith("/") else "xl/" + target
    if archive.getinfo(path).file_size > 2 << 20:
        raise ValueError("Style table too large")
    styles = archive.xml(path)
    if styles.tag != ns + "styleSheet":
        raise ValueError("Unexpected styles")
    codes = {}
    for item in styles.iterfind(f"{ns}numFmts/{ns}numFmt"):
        key = _index(item.get("numFmtId"))
        code = item.get("formatCode")
        codes[key] = code if key not in codes and code and len(code) <= 128 else None
    (table,) = styles.findall(ns + "cellXfs")
    result = []
    for xf in table:
        if xf.tag != ns + "xf":
            raise ValueError("Ambiguous cell format order")
        key = _index(xf.get("numFmtId"))
        enabled = xf.get("applyNumberFormat", "1") in {"1", "true"}
        result.append([key, codes.get(key)] if enabled and key is not None else None)
    return result


def _date_system(book):
    props = book.findall("{*}workbookPr")
    if not props:
        return "1900"
    if len(props) == 1:
        value = props[0].get("date1904", "0")
        if value in {"1", "true"}:
            return "1904"
        if value in {"0", "false"}:
            return "1900"
    return "unknown"


def _format_label(numeric, styles, epoch):
    """Annotate only real numeric records. Labels do not count as source text."""
    incomplete = " [formats incomplete, check XML]"
    if not numeric:
        return ""
    if len(numeric) > 8:
        return incomplete
    values = {
        address: styles[index] if index is not None and index < len(styles) else None
        for address, index in numeric.items()
    }
    packed = json.dumps(values, separators=(",", ":")).replace("|", r"\u007c")
    return f" [epoch={epoch} numFmt={packed}]" if len(packed) <= 512 else incomplete


def _can_affect_rows(xml, tag, first, last):
    """Withhold direct formats unless every range is clearly outside this request."""
    for node in xml.iterfind(".//{*}" + tag):
        if tag == "mergeCells":
            refs = [item.get("ref", "") if item.tag.endswith("}mergeCell") else "" for item in node]
        else:
            # Extension elements can store sqref as a child. Treat those as unknown.
            refs = node.get("sqref", "").split()
        if not refs:
            return True
        for ref in refs:
            left, sep, right = ref.partition(":")
            x, a = _coordinate(left)
            y, b = _coordinate(right) if sep else (x, a)
            if not (1 <= x <= y <= 16384 and 1 <= a <= b <= 1048576):
                return True
            if a <= last and first <= b:
                return True
    return False


def _check_chart_sheet(archive, book, rels, tab, link, target):
    """Recognize a standalone chart, without following the drawing or crediting cells."""
    ns = book.tag.removesuffix("workbook")
    relation = _SHEET_RELATIONS.get(ns)
    if (
        not relation
        or tab.tag != ns + "sheet"
        or tab.get("{" + relation[:-1] + "}id") != link.get("Id")
        or rels.tag != _PACKAGE_REL + "Relationships"
        or link.tag != _PACKAGE_REL + "Relationship"
        or link.get("Type") != relation + "chartsheet"
        or not re.fullmatch(r"chartsheets/[^/\\?#%]+\.xml", target)
        or archive.xml("xl/" + target).tag != ns + "chartsheet"
    ):
        raise ValueError("Unsupported chart sheet reference")


def _sheet_links(rels, expected):
    """Keep a second possible worksheet from redirecting the lookup."""
    if rels.tag.rpartition("}")[2] != "Relationships":
        raise ValueError("Unexpected relationship table")
    # A private vocabulary may supply a preview only if the types agree.
    kinds = {r.get("Type") for r in rels}
    families = {(kind or "").rpartition("/")[0] for kind in kinds}
    family = next(iter(families)) if len(families) == 1 else ""
    relation = expected
    if family and (not expected or family + "/" not in _SHEET_RELATIONS.values()):
        relation = family + "/"
    if not relation and kinds != {None}:
        raise ValueError("Inconsistent worksheet vocabulary")
    targets = {}
    styles = set()
    for link in rels:
        key = link.get("Id")
        target = link.get("Target", "").removeprefix("/xl/")
        if (
            relation
            and link.get("Type") == relation + "styles"
            and link.tag == _PACKAGE_REL + "Relationship"
            and link.get("TargetMode", "Internal") == "Internal"
            and re.fullmatch(r"[^/\\?#%]+\.xml", target)
        ):
            styles.add(key)
        else:
            targets[key] = None if key in targets else link
    return relation, targets, styles


def _xlsx(archive, sheet, first, last, formats=False):
    book = archive.xml("xl/workbook.xml")
    rels = archive.xml("xl/_rels/workbook.xml.rels")
    ns = book.tag.removesuffix("workbook")
    expected = _SHEET_RELATIONS.get(ns)
    relation, targets, style_ids = _sheet_links(rels, expected)
    strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        strings = [_text(s) for s in archive.xml("xl/sharedStrings.xml").findall("{*}si")]
    sheets = book.findall("{*}sheets/{*}sheet")
    if sheet and not any(s.get("name") == sheet for s in sheets):
        raise ValueError(
            "Available sheets include "
            + ", ".join(_sheet_text(s.get("name", "")) for s in sheets[:8])
        )
    styles = None
    if formats:
        with contextlib.suppress(*_READ_ERRORS):
            styles = _number_formats(archive, book, rels)
    epoch = _date_system(book) if formats else None
    for tab in sheets:
        name = tab.get("name")
        if sheet and sheet != name:
            continue
        label_name = _sheet_text(name or "")
        keys = [v for k, v in tab.items() if k.endswith("}id")]
        # A vendor extension can have the same local name as the relationship ID.
        if relation:
            key = tab.get("{" + relation[:-1] + "}id")
        else:
            key = keys[0] if len(keys) == 1 else None
        link = targets.get(key) if key else None
        if (
            link is None
            or link.get("TargetMode", "Internal") != "Internal"
            or link.tag != rels.tag.removesuffix("Relationships") + "Relationship"
            or (relation != expected and len(keys) != 1)
        ):
            raise ValueError("Unsupported or external sheet reference")
        target = link.get("Target", "").removeprefix("/xl/")
        if link.get("Type", "").endswith("/chartsheet") or target.startswith("chartsheets/"):
            if len(keys) != 1 or key in style_ids:
                raise ValueError("Ambiguous chart sheet reference")
            _check_chart_sheet(archive, book, rels, tab, link, target)
            yield None, f"Chart sheet {label_name} skipped. Check the chart separately."
            continue
        if not target.startswith("worksheets/") or (
            relation and (tab.tag != ns + "sheet" or link.get("Type") != relation + "worksheet")
        ):
            raise ValueError("Unsupported or external sheet reference")
        xml = archive.xml("xl/" + target)
        if relation and xml.tag != ns + "worksheet":
            raise ValueError("Unexpected worksheet part")
        preview = (
            key in style_ids
            or relation != expected
            or (expected and rels.tag != _PACKAGE_REL + "Relationships")
        )
        state = " [hidden sheet]" if tab.get("state", "visible") != "visible" else ""
        if preview:
            state += " [unverified sheet link]"
        columns = _hidden_columns(xml)
        warning = ""
        if formats:
            # Warn on every returned row, even when the request starts late.
            hazards = [
                tag
                for tag in ("mergeCells", "conditionalFormatting")
                if _can_affect_rows(xml, tag, first, last)
            ]
            if hazards:
                warning = " [" + ", ".join(hazards) + ", check XML]"
            elif preview or not styles:
                warning = " [formats unavailable, check XML]"
        previous = 0
        for row in xml.iterfind("{*}sheetData/{*}row"):
            number = int(row.get("r", previous + 1))
            if not previous < number <= 1048576:
                raise ValueError("Invalid row sequence")
            previous = number
            if first <= number <= last:
                numeric = {} if styles and not warning else None
                cells = list(_cells(row, number, strings, numeric))
                if preview:
                    for cell in cells:
                        cell.citable = False
                hidden = " [hidden row]" if row.get("hidden") in {"true", "1"} else ""
                label = warning or _format_label(numeric, styles, epoch)
                yield f"{label_name}!{number}{state}{hidden}{columns}{label}", cells


def _simple_note(raw, item):
    """Exclude rich, conditional, hidden and status-dependent values."""
    import ctypes

    if any(
        raw.FPDFAnnot_HasKey(item, key) for key in (b"IRT", b"State", b"StateModel", b"RC", b"OC")
    ):
        return False
    number = ctypes.c_float()
    if raw.FPDFAnnot_HasKey(item, b"CA") and not (
        raw.FPDFAnnot_GetNumberValue(item, b"CA", ctypes.byref(number)) and number.value == 1
    ):
        return False
    if not raw.FPDFAnnot_HasKey(item, b"F"):
        return True
    allowed = (
        raw.FPDF_ANNOT_FLAG_PRINT
        | raw.FPDF_ANNOT_FLAG_NOZOOM
        | raw.FPDF_ANNOT_FLAG_NOROTATE
        | raw.FPDF_ANNOT_FLAG_READONLY
        | raw.FPDF_ANNOT_FLAG_LOCKED
    )
    flags = raw.FPDFAnnot_GetFlags(item)
    return (
        flags & ~allowed == 0
        and raw.FPDFAnnot_GetNumberValue(item, b"F", ctypes.byref(number))
        and number.value == flags
    )


def _comment(pdf, page, item):
    """Read only a simple Text annotation's message and stored page rectangle."""
    import ctypes

    raw = pdf.raw
    if raw.FPDFAnnot_GetValueType(item, b"Contents") != raw.FPDF_OBJECT_STRING:
        return None
    if not _simple_note(raw, item):
        return None
    get = raw.FPDFAnnot_GetStringValue
    size = get(item, b"Contents", None, 0)
    if not 2 < size <= 4096 or size % 2:
        return None
    buf = (ctypes.c_ushort * (size // 2))()
    if get(item, b"Contents", buf, size) != size or buf[-1]:
        return None
    text = bytes(buf)[:-2].decode("utf-16-le").translate(_BREAKS).replace("\t", " ")
    if not text.strip() or not text.isprintable() or "\ufffd" in text:
        return None
    rect = raw.FS_RECTF()
    if not raw.FPDFAnnot_GetRect(item, ctypes.byref(rect)):
        return None
    x0, y0, x1, y1 = page.get_bbox()
    if not (x0 <= rect.left < rect.right <= x1 and y0 <= rect.bottom < rect.top <= y1):
        return None
    # Convert on a finer grid before rounding out to the viewer's thousandths.
    conv = pdf.PdfPosConv(page, (0, 0, 1_000_000, 1_000_000, 0))
    a = conv.to_bitmap(rect.left, rect.bottom)
    b = conv.to_bitmap(rect.right, rect.top)
    xs, ys = zip(a, b, strict=True)
    left, top = min(xs) // 1000, min(ys) // 1000
    right, bottom = math.ceil(max(xs) / 1000), math.ceil(max(ys) / 1000)
    if 0 <= left < right <= 1000 and 0 <= top < bottom <= 1000:
        return [left, top, right, bottom], text
    return None


def _comments(pdf, page, number):
    raw = pdf.raw
    count = raw.FPDFPage_GetAnnotCount(page)
    if not 0 <= count <= 64:
        yield None, f"p{number} comments skipped, unreadable or over 64 annotations"
        return
    skipped = []
    other = []
    rows = []
    for index in range(count):
        item = raw.FPDFPage_GetAnnot(page, index)
        if not item:
            skipped.append(index + 1)
            continue
        try:
            if raw.FPDFAnnot_GetSubtype(item) != raw.FPDF_ANNOT_TEXT:
                other.append(index + 1)
                continue
            result = _comment(pdf, page, item)
        except _READ_ERRORS:
            result = None
        finally:
            raw.FPDFPage_CloseAnnot(item)
        if result:
            box, text = result
            rows.append((f"p{number} comment {index + 1} (unverified) stored box {box}", text))
        else:
            skipped.append(index + 1)
    if skipped:
        yield None, f"p{number} skipped {skipped}, check replies and status"
    if other:
        yield None, f"p{number} other annotations {other}, check with view"
    yield from rows


def _pdf(data, first, last, comments=False):
    import pypdfium2 as pdf

    with pdf.PdfDocument(data) as doc:
        if first > len(doc):
            raise ValueError(f"Only {len(doc)} pages")
        for n in range(first, min(len(doc), last) + 1):
            with contextlib.closing(doc[n - 1]) as page:
                if comments:
                    yield from _comments(pdf, page, n)
                    continue
                with contextlib.closing(page.get_textpage()) as text:
                    body = text.get_text_bounded()
            if not body.strip():
                yield f"p{n}", None
            for i, line in enumerate(body.splitlines(), 1):
                yield f"p{n} L{i}", line


def _records(ref, files, formats=False, comments=False):
    path, member, sheet, first, last = _address(ref)
    data = files[path]
    if isinstance(data, str):
        raise OSError(data)
    if member:
        with _Package(io.BytesIO(data)) as archive:
            data = archive.part(member)
    ext = (member or path).rsplit(".", 1)[-1].lower()
    if comments and ext != "pdf":
        raise ValueError("comments requires a PDF")
    if ext == "pdf":
        yield from _pdf(data, first, last, comments)
    elif ext in ("docx", "xlsx"):
        with _Package(io.BytesIO(data)) as archive:
            if ext == "docx":
                yield from _docx(archive, first, last)
            else:
                yield from _xlsx(archive, sheet, first, last, formats)
    elif ext == "zip":
        raise ValueError("Specify the exact ZIP member using archive.zip::member")
    else:
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        with io.TextIOWrapper(io.BytesIO(data), encoding) as text:
            for i, line in enumerate(text, 1):
                if i > last:
                    break
                if "\x00" in line:
                    raise ValueError("Binary file, try view")
                if i >= first:
                    yield f"L{i}", line.rstrip("\n")


def _lines(paths, files, query, formats=False, comments=False):
    """Carry source identities outside the untrusted file text."""
    needle = query.casefold()
    for ref in paths:
        yield None, f"--- {ref} ---\n"
        source = _address(ref)[0]
        found = False
        try:
            for label, content in _records(ref, files, formats, comments):
                if label is None:
                    yield None, f"[{content}]\n"
                elif content is None:
                    yield None, f"{label} [no text, check with view]\n"
                else:
                    fields = content if isinstance(content, list) else [content]
                    if not any(
                        s.matches(needle)
                        if isinstance(s, _Cell)
                        else s.strip() and (not needle or needle in s.casefold())
                        for s in fields
                    ):
                        continue
                    yield None, f"{label} | "
                    for i, field in enumerate(fields):
                        if i:
                            yield None, " | "
                        if isinstance(field, _Cell):
                            yield from field.pieces(source)
                        else:
                            yield source, field
                    yield None, "\n"
                    found = True
            if not found and comments:
                yield None, "[no matching simple PDF comments]\n"
            elif not found:
                yield None, "[no match in extracted text]\n" if needle else "[no text in range]\n"
        except _READ_ERRORS as exc:
            # A malformed file, including a PDFium decoder error, must not hide later sources.
            yield None, f"[error {str(exc)[:240]}]\n"


def first_visible(text):
    """Return a character offset, excluding blank, control and replacement characters."""
    for index, char in enumerate(text):
        if char.isprintable() and char not in " \ufffd":
            return index
    return None


def _window(lines, offset, limit):
    skip = offset
    text = ""
    starts = {}
    marker = ""
    for source, line in lines:
        if skip >= len(line):
            skip -= len(line)
            continue
        if source:
            visible = first_visible(line[skip : skip + limit - len(text)])
            if visible is not None:
                starts.setdefault(source, len(text) + visible)
        text += line[skip : skip + limit + 1]
        skip = 0
        if len(text) > limit:
            length = limit - 32
            text = text[:length]
            marker = f"\n[more at offset={offset + length}]"
            break
    return text + marker or "[end of results]", [k for k, v in starts.items() if v < len(text)]


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (512 << 20, 512 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    src = sys.stdin.buffer
    paths, query, offset, limit, sizes, formats, comments = json.loads(src.readline(400_000))
    files = {k: src.read(v) if isinstance(v, int) else v for k, v in sizes.items()}
    result = _window(_lines(paths, files, query, formats, comments), offset, limit)
    sys.stdout.buffer.write(json.dumps(result).encode())
