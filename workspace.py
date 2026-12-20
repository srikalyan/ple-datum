"""The only interface between generated actions and the isolated project."""

import asyncio
import json
import re
import shlex
from pathlib import Path, PurePosixPath

import taskbridge
from delivery import ZipRecord, project_path
from evidence import SPEC as EVIDENCE
from evidence import evidence, first_visible
from model import Call, Observation
from receipts import Attempts, Receipts, format_receipt, page
from viewport import view
from word_writer import WordWriter

MAX_BATCH = 32
MAX_PATHS = 24
CHECKABLE = {".zip", ".ifc", ".xlsx", ".docx", ".py", ".csv", ".tsv", ".json", ".pdf"}
FILE_ACTIONS = {"bash", "python", "write_file", "edit_text", "pack_zip"}
SIDE_EFFECTS = FILE_ACTIONS | {"mcp_call"}
TOOL_ERRORS = (
    taskbridge.TaskError,
    taskbridge.MCPError,
    ValueError,
    TypeError,
    KeyError,
    OSError,
    OverflowError,
    AttributeError,
)


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    tail = limit // 4
    return text[: limit - tail] + f"\n[truncated {len(text) - limit} characters]\n" + text[-tail:]


def workbook_holds(calls: list[Call]) -> dict[int, str]:
    """A later action may rely on the workbook or an application call we rejected."""
    held = {}
    for i, call in enumerate(calls[:MAX_BATCH]):
        if held and call.name in SIDE_EFFECTS:
            held[i] = (
                "Action not executed after XLSX refusal. Check state and request again if needed."
            )
        elif call.name in {"write_file", "edit_text", "mcp_call"} and isinstance(call.args, dict):
            application = call.name == "mcp_call"
            path = call.args.get("save_to" if application else "path")
            if isinstance(path, str) and PurePosixPath(path).suffix.lower() == ".xlsx":
                held[i] = (
                    "Error: Application not called. Use a .json path for save_to or omit it."
                    if application
                    else "Error: This call wrote nothing. For XLSX use Python with an installed workbook library. "
                    "Preserve templates, reopen and verify cells, then rebuild and inspect any ZIP."
                )
    return held


def alignment_note(rows: list[dict]) -> str:
    hints = [
        (row["path"], row["alignment"])
        for row in rows
        if row.get("valid") is True and isinstance(row.get("alignment"), str)
    ]
    if not hints:
        return ""
    return "Possible column shift. Compare to the source. " + clip(json.dumps(hints), 900)


def tool(name: str, description: str, **fields: str) -> dict:
    props, required = {}, []
    for field, kind in fields.items():
        if kind.endswith("?"):
            kind = kind[:-1]
        else:
            required.append(field)
        if kind.endswith("[]"):
            props[field] = {"type": "array", "items": {"type": kind[:-2]}}
        else:
            props[field] = {"type": kind}
    return {
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": props, "required": required},
    }


COMMANDS = [
    tool(
        "bash",
        "Run a shell command in a fresh bash in the project. Timeout in seconds. "
        "Keep scratch files in /tmp. For PDF text use evidence or pdftotext -layout file.pdf - "
        "with the final dash for stdout. Omitting it can create file.txt beside the PDF.",
        command="string",
        timeout="integer?",
    ),
    tool(
        "python",
        "Run Python 3 source once. Print results. Only files persist. "
        "Use write_file to save a program before testing it.",
        code="string",
        timeout="integer?",
    ),
    tool(
        "read_file",
        "Read UTF-8 text with optional character offset and limit.",
        path="string",
        offset="integer?",
        limit="integer?",
    ),
    tool(
        "write_file",
        "Write UTF-8 text, creating directories. Overwrites unless append is true. "
        "For .docx, supply the complete text of a new Word document, one paragraph per "
        "line, with optional #, ## or ### headings. Can revise its own verified draft. "
        "No DOCX append or template replacement. Use Python for templates and .xlsx files.",
        path="string",
        content="string",
        append="boolean?",
    ),
    tool(
        "edit_text",
        "Replace one exact unique substring of a UTF-8 file up to 2 MiB. "
        "Use unique context. Checks Python syntax for .py files. Use Python for .xlsx.",
        path="string",
        old="string",
        new="string",
    ),
    tool(
        "view",
        "View one PDF or TIFF page (1-based, default 1) or image. Optional crop is "
        "[left,top,right,bottom] in 0..1000 units from top left. Alternatively find a phrase "
        "in the PDF text layer (whole words, case insensitive). Occurrence 1..32 selects a "
        "distinct crop in search order, default 1. Verify full labels and marks visually.",
        path="string",
        page="integer?",
        crop="integer[]?",
        find="string?",
        occurrence="integer?",
    ),
    EVIDENCE,
    tool(
        "inspect_files",
        "Check up to 24 delivered files on disk: ZIP members, CSV/JSON, Office "
        "structure, Python syntax or basic header. Also perform your own engineering tests.",
        paths="string[]",
    ),
    tool(
        "checkpoint",
        "Replace durable working notes with evidence, script paths, "
        "open checks and next steps. Optional paths are current final outputs only.",
        notes="string",
        paths="string[]?",
    ),
]
PACK = tool(
    "pack_zip",
    "Create or replace a ZIP in an existing folder. Supply path, staging root and exact "
    "relative member paths under root. Include only requested files. Up to 512 nonempty files "
    "and 64 MiB total. Verifies names and contents. Check all requirements separately.",
    path="string",
    root="string",
    members="string[]",
)
APPS = [
    tool(
        "mcp_find",
        "Discover local application tools. Empty query lists names. Keywords search. "
        "An exact name returns its definition only. Use mcp_call to execute. "
        "Continue at the shown offset in JSON characters for a definition or rows for a list.",
        query="string",
        server="string?",
        offset="integer?",
    ),
    tool(
        "mcp_call",
        "Execute one authorized local application operation and return its result. "
        "Use this directly instead of shell or HTTP clients. Pass arguments as a JSON "
        "object encoded in a string. Omit for a no-input tool. Optional save_to stores "
        "the full JSON result in a task file. Omit retry_of unless a repeated request "
        "was held and you checked the operation is still needed.",
        tool="string",
        arguments="string?",
        server="string?",
        save_to="string?",
        retry_of="integer?",
    ),
    tool(
        "mcp_result",
        "Read a stored long result without repeating an operation. Follow the shown "
        "result_id and character offset. Offset 0 restarts the text. For new records "
        "use the application's own cursor.",
        result_id="integer",
        offset="integer?",
    ),
]
INSPECTOR = Path(__file__).with_name("inspect_files.py").read_text(encoding="utf-8")
PACKER = Path(__file__).with_name("zip_writer.py").read_text(encoding="utf-8")
EDITOR = Path(__file__).with_name("edit_text.py").read_text(encoding="utf-8")


def paths_list(value) -> list[str]:
    if not isinstance(value, list) or not all(
        isinstance(p, str) and p.strip() and "\0" not in p for p in value
    ):
        raise ValueError("paths must be an array of nonempty file names")
    return list(dict.fromkeys(value))


def inspection_rows(result: str) -> list[dict]:
    """A malformed or repeated result cannot establish a file's status."""
    if not result.startswith("exit 0\n"):
        return []
    try:
        rows = json.loads(result.split("\n", 1)[1])["files"]
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return []
        names = [r["path"] for r in rows]
        if all(isinstance(p, str) for p in names) and len(set(names)) == len(rows):
            return rows
    except (KeyError, TypeError, ValueError):
        pass
    return []


def definition_page(spec, offset, limit):
    header = (
        "Definition only. Tool not executed. To run an authorized operation, use "
        "mcp_call with this tool name and its arguments.\n"
    )
    return page(json.dumps(spec, ensure_ascii=False), header, offset, limit, "definition")


def search_page(matches, offset, limit):
    total = len(matches)
    text = f"{total} matches, showing from {offset}. Query exact name for schema."
    if offset and offset >= total:
        return text + "\n[end of results]"
    more = ""
    for index, (_, name, desc) in enumerate(matches[offset : offset + 40], offset + 1):
        marker = f"\n[more at offset {index} of {total}]" if index < total else ""
        if not name.isprintable() or re.search(r'[\s"\\]', name):
            name = json.dumps(name)
        row = f"{name} {desc}".rstrip()
        room = limit - len(text) - len(marker) - 1
        if len(row) > room:
            if index > offset + 1:
                break
            row = name if len(name) <= room else "[Tool name too long to display]"
        text += "\n" + row
        more = marker
    return text + more


class Apps:
    def __init__(self, session, limit=20000):
        self.session = session
        self.limit = limit
        self.servers = {s["name"]: s["url"] for s in session.mcp_servers}
        self.receipts = Receipts(limit, MAX_BATCH)
        self.attempts = Attempts()
        self.copy_targets: set[str] = set()
        self.catalogs: dict[str, tuple[taskbridge.MCPClient, dict]] = {}

    async def connect(self, server: str):
        if not server and len(self.servers) == 1:
            server = next(iter(self.servers))
        if server not in self.servers:
            raise ValueError(f"Choose server from {list(self.servers)}")
        if server not in self.catalogs:
            client = taskbridge.MCPClient(self.session, self.servers[server])
            await client.initialize()
            tools = {t["name"]: t for t in await client.list_tools()}
            self.catalogs[server] = (client, tools)
        client, tools = self.catalogs[server]
        return self.servers[server], client, tools

    async def find(self, query: str, server: str = "", offset: int = 0):
        _, _, tools = await self.connect(server)
        offset = max(0, int(offset))
        if query in tools:
            return definition_page(tools[query], offset, self.limit)
        words = set(re.findall(r"\w+", query.casefold().replace("_", " ")))
        matches = []
        for name, spec in tools.items():
            desc = spec["description"]
            score = sum(3 * (w in name.casefold()) + (w in desc.casefold()) for w in words)
            if score or not words:
                snippet = " ".join(desc[:140].splitlines()) if words else ""
                matches.append((-score, name, snippet))
        return search_page(sorted(matches), offset, self.limit)

    async def call(
        self, tool: str, arguments="{}", server: str = "", save_to: str = "", retry_of=None
    ) -> tuple[str, str | None]:
        """Return the preview and an optional shorter version without copy diagnostics."""
        if not isinstance(save_to, str) or re.search(r"[\x00\ud800-\udfff]", save_to):
            raise ValueError("save_to must be a UTF-8 path without NUL bytes")
        destination, client, tools = await self.connect(server)
        if tool not in tools:
            raise ValueError("Unknown tool. Use mcp_find to look up its name.")
        args = json.loads(arguments) if isinstance(arguments, str) else arguments
        if not isinstance(args, dict):
            raise TypeError("Arguments must be a JSON object")
        missing = set(tools[tool]["inputSchema"].get("required", [])) - args.keys()
        if missing:
            raise ValueError(f"Missing fields {sorted(missing)}. Query mcp_find for schema.")
        key = self.attempts.start(destination, tool, args, retry_of)
        try:
            result = await client.call_tool(tool, args)
            if not isinstance(result, dict):
                raise taskbridge.MCPError("Expected an application response object.")
            headers = getattr(client, "headers", None)
            protocol = headers.get("MCP-Protocol-Version", "") if isinstance(headers, dict) else ""
            receipt, valid = format_receipt(
                result, protocol=protocol, schema=tools[tool].get("outputSchema")
            )
        except TOOL_ERRORS as error:
            await self.session.log("Application outcome unconfirmed.")
            notice = "Application outcome unconfirmed. Check state before any repeat. "
            return notice + clip(str(error), 1000), None
        failed = result.get("isError") is True
        prefix = "Error from application." if failed else "Application result"
        confirmed = valid and not failed
        if not valid:
            prefix += " Malformed reply, outcome unconfirmed. Check state before any repeat."
        await self.session.log(prefix)
        diagnostic = ""
        if save_to:
            try:
                data = json.dumps(result, ensure_ascii=False)
                self.copy_targets.add(save_to)
                await self.session.write_file(save_to, data)
                prefix += f"\nFull result saved to {save_to}"
            except TOOL_ERRORS as error:
                confirmed = False
                await self.session.log("Receipt copy incomplete.")
                prefix += "\nReceipt copy incomplete. Do not repeat the call. Check state."
                diagnostic = "\nCopy error: " + clip(str(error), 500)
        before = self.receipts.serial
        preview = self.receipts.preview(f"{prefix}\n{receipt}{diagnostic}")
        if confirmed:
            self.attempts.confirmed(key)
        if not diagnostic:
            return preview, None
        # Keep the application reply's ends even when a long copy error follows.
        if self.receipts.serial != before:
            prefix += f" [mcp_result result_id={self.receipts.serial}]"
        return preview, clip(f"{prefix}\n{receipt}", 180)


class Workspace:
    def __init__(
        self,
        session: taskbridge.Session,
        limit: int = 20000,
        *,
        time_left=None,
        recovery=True,
        declared: list[str] | None = None,
    ):
        self.session = session
        self.time_left = time_left or session.time_left
        self.recovery = recovery
        self.declared = declared or []
        self.apps = Apps(session, limit)
        self.word = WordWriter(session, self._publish)
        self.limit = limit
        self.notes = ""
        self.paths: list[str] = []
        self.written: list[str] = []
        self._zip: ZipRecord | None = None
        self.write_targets: set[str] = set()
        self.change_tools: set[str] = set()
        self.change_attempts = 0
        self.inspected: list[str] = []
        self.actions = 0
        # Whether the inspection followed an acknowledged write to this location.
        self.audited: dict[str, bool] = {}
        # A later action can replace the same file through another name.
        self._early_valid: dict[str, str] = {}
        # Early failures have no known digest. They qualify a handoff but cannot skip a recheck.
        self._formats: dict[str, tuple[str | None, bool]] = {}
        self._explicit_failures: set[str] = set()
        self.probed: set[str] = set()
        self.probes = 0
        self.declarations = COMMANDS + (APPS if self.apps.servers else [])
        brief = getattr(session, "instruction", "")
        if isinstance(brief, str) and re.search(r"\b(?:zip|archives?)\b", brief, re.IGNORECASE):
            self.declarations.append(PACK)

    def review_exclusions(self) -> set[str]:
        """A destination may change even if the write is never acknowledged."""
        return self.write_targets | self.apps.copy_targets | set(self.written)

    async def _execute(self, command: str, timeout: int = 120):
        if not isinstance(command, str) or not command.strip():
            raise ValueError("Expected nonempty command")
        remaining = self.time_left()
        # Keep time to inspect or explain the result, even on short local trials.
        ceiling = 600
        if remaining is not None:
            reserve = min(45, max(2, remaining / 4))
            ceiling = min(ceiling, int(remaining - reserve))
        result = await self.session.exec(command, max(1, min(int(timeout), ceiling)))
        status = f"exit {result['exit_code']}"
        if result.get("timed_out"):
            status += ", timed out"
        if result.get("truncated"):
            status += ", truncated at source"
        output = result.get("output", "")
        if result["exit_code"] and (
            re.search(r"ModuleNotFoundError:|ImportError:|command not found", output)
            or re.search(r"\bpip(?:3(?:\.\d+)?)?\s+install\b", command)
        ):
            if self.recovery:
                await self.session.log("Offline dependency guidance shown.")
                status += (
                    "\nThis task is offline. Avoid package downloads. For images and PDF crops call "
                    "view directly. For document text or rows call evidence. Both work outside "
                    "task Python. For calculations check installed alternatives or the standard library."
                )
            else:
                await self.session.log("Offline dependency guidance withheld.")
        return status + "\n" + output

    async def _publish(self, fields, timeout):
        values = shlex.join(fields)
        if len(values.encode()) > 64_000 or "\0" in values:
            raise ValueError("Use shorter valid names or a project script")
        self.write_targets.add(fields[1])  # Destination for either --zip or --docx.
        return await self._execute(
            "python3 -I -S - " + values + " <<'DATUM_ZIP'\n" + PACKER + "\nDATUM_ZIP", timeout
        )

    async def inspect(self, paths: list[str], *, timeout: int = 120, identity=False) -> str:
        mode = "--identity" if identity else "--"
        command = "python3 -I -S - " + shlex.join([mode, *paths])
        return await self._execute(
            command + " <<'DATUM_END'\n" + INSPECTOR + "\nDATUM_END", timeout
        )

    async def _observed(self, paths: list[str]) -> list[dict]:
        """Only use an unambiguous result for a requested file that actually exists."""
        try:
            async with asyncio.timeout(15):
                result = await self.inspect(paths, timeout=15, identity=True)
            return [
                r for r in inspection_rows(result) if r.get("exists") is True and r["path"] in paths
            ]
        except (
            TimeoutError,
            taskbridge.TaskError,
            KeyError,
            TypeError,
            AttributeError,
            ValueError,
        ):
            return []

    def _remember_inspection(self, paths: list[str], rows: list[dict]):
        """Record failures on acknowledged writes. A pass can also clear a script's failure."""
        if not self.declared:
            return
        directory = self.session.workdir
        declared = {project_path(directory, p): p for p in self.declared}
        issued = {
            project_path(directory, p) for p in self.written if ".." not in PurePosixPath(p).parts
        }
        locations = [project_path(directory, r["path"]) for r in rows]
        for row, location in zip(rows, locations):
            path = declared.get(location)
            if (
                not path
                or locations.count(location) != 1
                or row["path"] not in paths
                or ".." in PurePosixPath(row["path"]).parts
                or row.get("exists") is not True
            ):
                continue
            if row.get("valid") is False and location in issued:
                self._early_valid.pop(path, None)
                self._formats[path] = None, False
                self._explicit_failures.add(path)
            elif row.get("valid") is True:
                self._formats.pop(path, None)
                self._explicit_failures.discard(path)

    @property
    def failed_formats(self) -> list[str]:
        return [path for path, (_, ok) in self._formats.items() if not ok]

    @property
    def needs_format_recheck(self) -> bool:
        # Without a repair turn, avoid repeating a check the writer just requested.
        return any(p not in self._explicit_failures for p in self.failed_formats)

    async def closing_check(self, changed: dict[str, str], *, replacements_only=False) -> str:
        """An earlier pass can become obsolete even without a repair turn."""
        paths = []
        for path, digest in changed.items():
            if PurePosixPath(path).suffix.lower() not in CHECKABLE:
                continue
            previous, valid = self._formats.get(path, (self._early_valid.get(path), True))
            if replacements_only and (not valid or not previous):
                continue
            if previous != digest:
                paths.append(path)
        if not paths:
            return ""
        observed = await self._observed(paths)
        failures = []
        for row in observed:
            path, valid = row["path"], row.get("valid")
            if isinstance(valid, bool):
                # The initial snapshot may have read a different revision.
                self._formats[path] = row.get("sha256"), valid
            if valid is False:
                failures.append({k: row[k] for k in ("path", "warnings", "syntax") if k in row})
        # A previous failure still qualifies the summary. Only fresh evidence
        # can justify a new request to edit the project.
        # Possible column shifts are advisory. Never reopen a handoff on that basis.
        if not failures:
            return ""
        return "Saved file failed a format check. Verify before revising. " + clip(
            json.dumps(failures), 1400
        )

    async def first_check(
        self, calls: list[Call], targets: list[str], *, declared: list[str] | None = None
    ) -> str:
        """Check the first concrete candidate, leaving the task's files untouched."""
        if self.probes >= 4 or not targets:
            return ""
        if declared is None:
            declared = self.declared
        held = workbook_holds(calls)
        invoked = " ".join(
            str(c.args)
            for i, c in enumerate(calls[:MAX_BATCH])
            if i not in held and c.name in SIDE_EFFECTS
        )
        notes = " ".join(str(c.args) for c in calls if c.name == "checkpoint")
        directory = self.session.workdir
        issued = {project_path(directory, path) for path in self.written}
        locations = {p: project_path(directory, p) for p in targets}
        candidates = [
            p
            for p, location in locations.items()
            if self.audited.get(location) != (location in issued)
            # Keep the final probe for a confirmed write. A checkpoint alone gets one look.
            and (self.probes < 3 or location in issued)
            and (
                PurePosixPath(p).name in invoked
                or (location not in self.probed and PurePosixPath(p).name in notes)
            )
            and PurePosixPath(p).suffix.lower() in CHECKABLE
        ]
        if not candidates:
            return ""
        self.probes += 1
        self.probed.update(locations[p] for p in candidates)
        observed = await self._observed(candidates)
        if not observed:
            return ""
        note = alignment_note(observed)
        for row in observed:
            path = row["path"]
            digest = row.pop("sha256", None)
            location = locations[path]
            row.pop("alignment", None)
            if not self._zip:
                self._zip = ZipRecord.observed(directory, location, row, issued)
            self.audited[location] = location in issued
            if location not in issued:
                continue
            if row.get("valid") is True:
                self._formats.pop(path, None)
                if digest:
                    self._early_valid[path] = digest
            elif row.get("valid") is False and declared and path in declared:
                self._formats[path] = None, False
        return (
            "\nFirst file check. Valid refers only to format checks. Compare actual contents "
            "to required items and verify calculations.\n"
            + (note + "\n" if note else "")
            + clip(json.dumps(observed), 1800)
        )

    def _checkpoint(self, args: dict) -> Observation:
        notes = args["notes"]
        if not isinstance(notes, str):
            raise TypeError("Checkpoint notes must be text")
        paths = paths_list(args["paths"]) if "paths" in args else self.paths
        cap = min(20000, max(6000, self.limit))
        self.notes = clip(notes, cap) if notes.strip() else ""
        self.paths = paths[:MAX_PATHS]
        if not self.notes:
            receipt = "Cleared session notes."
        elif len(notes) > cap:
            tail = cap // 4
            receipt = (
                f"Checkpoint truncated. Kept the first {cap - tail} and last {tail} characters. "
                f"The middle was omitted. Replace with at most {cap} characters, "
                "including governing values and source locations."
            )
        else:
            receipt = "Saved notes in session memory."
        if len(paths) > MAX_PATHS:
            receipt += f" Only the first {MAX_PATHS} of {len(paths)} distinct paths were saved."
        elif "paths" in args and not paths:
            receipt += " Cleared candidate paths."
        return Observation(receipt)

    def zip_extended(self, targets: list[str]) -> bool:
        record = self._zip
        return bool(
            record
            and record.extended
            and any(project_path(self.session.workdir, path) == record.path for path in targets)
        )

    def _zip_write(self, path: str, content: str, append: bool) -> tuple[str, int] | None:
        if self._zip is None:
            return None
        source = project_path(self.session.workdir, path)
        if source == self._zip.path or (not append and source in self._zip.sources):
            self._zip = None
        elif source in self._zip.sources and isinstance(content, str):
            return source, len(content.encode())
        return None

    def _changing(self, name: str):
        # Even a repeated tool with no acknowledgement can replace the draft.
        self.change_attempts += 1
        self.change_tools.add(name)
        self._early_valid.clear()
        self._explicit_failures.clear()
        if name != "write_file":
            self._zip = None

    async def _dispatch(self, name: str, args: dict) -> Observation:
        if name in FILE_ACTIONS:
            self._changing(name)
        sources = []
        app_attempt = None
        match name:
            case "bash":
                text = await self._execute(**args)
            case "python":
                text = await self._execute(
                    "python3 -c " + shlex.quote(args["code"]), args.get("timeout", 120)
                )
            case "read_file":
                data = await self.session.read_file(args["path"])
                if b"\0" in data[:2048]:
                    raise ValueError(
                        "Binary data. Use view, inspect_files or a format-aware script."
                    )
                contents = data.decode("utf-8", "replace")
                offset = max(0, int(args.get("offset", 0)))
                count = max(1, min(int(args.get("limit", self.limit)), self.limit - 64))
                text = contents[offset : offset + count]
                if first_visible(text) is not None:
                    sources.append(args["path"])
                if offset + count < len(contents):
                    text += f"\n[more at offset {offset + count} of {len(contents)}]"
            case "write_file":
                path = args["path"]
                append = args.get("append", False)
                if not isinstance(append, bool):
                    raise TypeError("append must be a boolean")
                tracked = self._zip_write(path, args["content"], append)
                if PurePosixPath(path).suffix.lower() == ".docx":
                    size = await self.word.write(path, args["content"], append)
                    text = f"Wrote {path} ({size} bytes, DOCX text and bytes verified)"
                else:
                    if isinstance(args["content"], str):
                        self.write_targets.add(path)
                    size = await self.session.write_file(path, args["content"], append)
                    if self._zip and tracked:
                        self._zip.appended(*tracked, size)
                    text = f"Wrote {path} ({size} bytes)"
                self.written.append(path)
            case "edit_text":
                fields = [args[key] for key in ("path", "old", "new")]
                if not all(isinstance(s, str) and "\0" not in s for s in fields):
                    raise ValueError("Supply path, old and new as text")
                values = shlex.join(fields)
                if len(values.encode()) > 64_000:
                    raise ValueError("Use a smaller edit")
                self.write_targets.add(args["path"])
                text = await self._execute(
                    "python3 -I -S - " + values + " <<'DATUM_EDIT'\n" + EDITOR + "\nDATUM_EDIT",
                    15,
                )
                if text.startswith("exit 0\n"):
                    self.written.append(args["path"])
            case "pack_zip":
                members = args["members"]
                if not isinstance(members, list):
                    raise TypeError("Specify an array of 1 to 512 members")
                fields = [args["path"], args["root"], *members]
                if not all(isinstance(v, str) and v and "\0" not in v for v in fields):
                    raise ValueError("Supply nonempty path, root and member names")
                text = await self._publish(["--zip", *fields], 90)
                if text.startswith("exit 0\n"):
                    self.written.append(args["path"])
                    self._zip = ZipRecord.packed(
                        self.session.workdir, args["path"], args["root"], members
                    )
                elif "timed out" in text:
                    text += (
                        "\nCheck the destination and any .datum- temporary file before retrying."
                    )
            case "view":
                note, image = await view(self.session, **args)
                await self.session.log("Visual tool returned an image.")
                self.actions += 1
                return Observation(note, image, (args["path"],) if image else ())
            case "evidence":
                # Preserve the evidence reader's pagination marker after clipping.
                size = min(int(args.get("limit", 12000)), max(1, self.limit - 64))
                comments = args.get("comments", False)
                text = await evidence(
                    self.session,
                    args["paths"],
                    args.get("query", ""),
                    args.get("offset", 0),
                    size,
                    formats=args.get("formats", False),
                    comments=comments,
                    # A note alone cannot establish that the reviewer saw the drawing.
                    seen=None if comments else sources,
                )
            case "inspect_files":
                paths = paths_list(args["paths"])
                if len(paths) > MAX_PATHS:
                    raise ValueError(
                        f"Split inspections into groups of up to {MAX_PATHS} distinct paths"
                    )
                text = await self.inspect(paths)
                if text.startswith("exit 0\n"):
                    self.inspected = paths
                    if len(text) <= self.limit:
                        rows = inspection_rows(text)
                        self._remember_inspection(paths, rows)
                        sources = [
                            row["path"]
                            for row in rows
                            if row["path"] in paths
                            and isinstance(row.get("exists"), bool)
                            and isinstance(row.get("valid"), bool)
                        ]
            case "checkpoint":
                return self._checkpoint(args)
            case "mcp_find":
                text = await self.apps.find(**args)
            case "mcp_call":
                text, app_attempt = await self.apps.call(**args)
            case "mcp_result":
                text = self.apps.receipts.read(**args)
            case _:
                raise ValueError(f"Unknown tool {name}")
        self.actions += 1
        return Observation(clip(text, self.limit), sources=tuple(sources), app_attempt=app_attempt)

    async def _one(self, call: Call) -> Observation:
        before = self.apps.attempts.serial
        try:
            if not isinstance(call.args, dict):
                raise TypeError("Tool arguments must be valid JSON. Split long calls.")
            result = await self._dispatch(call.name, call.args)
        except TOOL_ERRORS as e:
            result = Observation("Error: " + clip(str(e), 1000))
        finally:
            # Application calls are serialized. Even cancellation can follow a write.
            attempted = call.name == "mcp_call" and self.apps.attempts.serial != before
            if attempted:
                self._changing(call.name)
        if attempted and result.app_attempt is None:
            result.app_attempt = clip(result.text, 180)
        return result

    async def run(self, calls: list[Call]) -> list[Observation]:
        """Overlap adjacent reads only. Serialize possible side effects."""
        self.apps.receipts.begin_round()
        self.apps.attempts.begin_round()
        out = []
        i = 0
        images = 0
        limit = min(len(calls), MAX_BATCH)
        held = workbook_holds(calls)
        while i < limit:
            if calls[i].name == "read_file":
                end = i + 1
                while end < min(i + 4, limit) and calls[end].name == "read_file":
                    end += 1
                out.extend(await asyncio.gather(*(self._one(c) for c in calls[i:end])))
                i = end
                continue
            if i in held:
                out.append(Observation(held[i]))
            elif calls[i].name == "view" and images >= 3:
                out.append(Observation("Request at most 3 views per round. Ask again next round."))
            else:
                result = await self._one(calls[i])
                images += bool(result.image)
                out.append(result)
            i += 1
        out.extend(
            Observation(f"Action not executed. Request at most {MAX_BATCH} calls per round.")
            for _ in calls[limit:]
        )
        return out
