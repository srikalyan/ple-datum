"""Per-task application attempts and bounded pages of received text."""

import hashlib
import json


def _header(item: dict, *fields: str) -> str:
    """Quote the selected fields without serializing payloads or protocol metadata."""
    info = {key: item[key] for key in fields if key in item}
    if not all(isinstance(v, str) for v in info.values()):
        raise ValueError("Invalid content fields")
    return json.dumps(info, ensure_ascii=False)


def _resource(item: object) -> str:
    if not isinstance(item, dict):
        raise TypeError("Expected a resource object")
    header = _header(item, "uri", "mimeType")
    if not item.get("uri"):
        raise ValueError("Missing resource URI")
    if "blob" in item and "text" not in item and isinstance(item["blob"], str):
        return f"Resource {header} [use save_to for binary]"
    if "blob" not in item and isinstance(item.get("text"), str):
        return f"Embedded resource {header}\n{item['text']}"
    raise ValueError("Expected text or a binary resource")


def _block_text(block: dict) -> str:
    if not isinstance(block, dict) or not isinstance(block.get("type"), str) or not block["type"]:
        raise ValueError("Missing content type")
    kind = block["type"]
    if kind == "text":
        if not isinstance(block.get("text"), str):
            raise ValueError("Missing application text")
        return block["text"]
    if kind == "resource":
        return _resource(block.get("resource"))
    if kind == "resource_link":
        if not block.get("uri") or not block.get("name"):
            raise ValueError("Missing link URI or name")
        header = _header(block, "uri", "name", "mimeType", "title", "description")
        return f"Resource link (unopened) {header}"
    if kind not in {"image", "audio"}:
        raise ValueError("Unknown application content type")
    if not block.get("mimeType") or not isinstance(block.get("data"), str):
        raise ValueError("Missing media data or type")
    return f"[{_header(block, 'type', 'mimeType')}, use save_to for binary]"


def _matches_shape(value, schema) -> bool:
    """Check only a declared root type and required keys. Never resolve references."""
    if schema is None or schema is True:
        return True
    if not isinstance(schema, dict):
        return False
    if isinstance(value, dict):
        required = schema.get("required", [])
        if not isinstance(required, list) or not all(
            isinstance(key, str) and key in value for key in required
        ):
            return False
    if "type" not in schema:
        return True
    kinds = schema["type"]
    if isinstance(kinds, str):
        kinds = [kinds]
    if not isinstance(kinds, list):
        return False
    if type(value) in (int, float):
        integral = type(value) is int or value.is_integer()
        return "number" in kinds or ("integer" in kinds and integral)
    names = {dict: "object", list: "array", str: "string", bool: "boolean", type(None): "null"}
    return type(value) in names and names[type(value)] in kinds


def format_receipt(result: dict, *, protocol: str = "", schema=None) -> tuple[str, bool]:
    """Return readable evidence and whether all blocks were well formed."""
    if result.get("isError") is True:
        schema = None  # The success schema cannot describe an application error.
    blocks = result.get("content", [])
    valid = isinstance(result.get("isError", False), bool) and (
        "content" in result or isinstance(result.get("structuredContent"), dict)
    )
    parts = []
    if isinstance(blocks, list):
        for block in blocks:
            try:
                parts.append(_block_text(block))
            except (TypeError, ValueError):
                parts.append("[Malformed content block]")
                valid = False
    else:
        valid = False
    if "structuredContent" in result:
        payload = result["structuredContent"]
        # MCP 2026-07-28 permits any JSON value. Earlier servers return an object.
        compatible = isinstance(payload, dict) or protocol == "2026-07-28"
        if compatible and _matches_shape(payload, schema):
            parts.append(json.dumps(payload, ensure_ascii=False))
        else:
            parts.append("[Malformed structured content]")
            valid = False
    elif schema is not None:
        parts.append("[Missing structured content]")
        valid = False
    return "\n".join(parts) or "[No text returned]", valid


class Attempts:
    """Require deliberate retries of identical calls with uncertain effects."""

    def __init__(self):
        self.serial = self.round = 0
        self.pending: dict[bytes, tuple[int, int | None]] = {}

    def begin_round(self):
        self.round += 1

    def start(self, destination: str, tool: str, args: dict, retry_of: int | None) -> bytes:
        data = json.dumps([destination, tool, args], sort_keys=True, allow_nan=False)
        key = hashlib.sha256(data.encode()).digest()
        if key not in self.pending:
            if retry_of is not None:
                raise ValueError("Not sent. No matching unresolved attempt. Check current state.")
        else:
            prior, held = self.pending[key]
            if held is None or held == self.round or type(retry_of) is not int or retry_of != prior:
                self.pending[key] = (prior, self.round)
                raise ValueError(
                    f"Not sent. Check application state for attempt {prior}. Only if still needed "
                    f"in a later round, repeat with retry_of={prior}. Never repeat to save a copy."
                )
        # Mark before dispatch. Losing a reply cannot rule out an earlier successful write.
        self.serial += 1
        self.pending[key] = (self.serial, None)
        return key

    def confirmed(self, key: bytes):
        del self.pending[key]


def page(text: str, header: str, offset: int, limit: int, kind: str) -> str:
    if offset >= len(text):
        return header + f"[end of {kind}]"
    room = limit - len(header)
    if len(text) - offset <= room:
        return header + text[offset:]
    if room <= 64:
        raise ValueError(f"Response budget too small for {kind}")
    end = offset + room - 64
    return header + text[offset:end] + f"\n[more at offset {end} of {len(text)}]"


class Receipts:
    """One task's recent long results, with no access to a client or filesystem."""

    CAP = 2_097_152  # Unicode characters across all records

    def __init__(self, limit: int, count: int):
        self.limit = limit
        self.count = count
        self.serial = 0
        self.saved: dict[int, str] = {}
        self.size = self.fresh = 0

    def begin_round(self):
        # None of the results of this batch have reached the writer yet.
        self.fresh = 0

    def preview(self, text: str) -> str:
        if len(text) <= self.limit:
            return text
        tail = self.limit // 4
        head = self.limit - tail - 72
        if head <= 0:
            return "Result truncated. Verify state."[: self.limit]
        if self.fresh + len(text) > self.CAP:
            hint = "[Batch too large to retain. Verify state before more actions.]"
        else:
            while len(self.saved) >= self.count or self.size + len(text) > self.CAP:
                self.size -= len(self.saved.pop(next(iter(self.saved))))
            self.serial += 1
            self.saved[self.serial] = text
            self.size += len(text)
            self.fresh += len(text)
            hint = f"[mcp_result result_id={self.serial} offset={head}]"
        # Put the continuation right after the application status, before any long field.
        start = len(text[:head].partition("\n")[0])
        return text[:start] + "\n" + hint + text[start:head] + "\n[…]\n" + text[-tail:]

    def read(self, result_id: int, offset: int = 0) -> str:
        if type(result_id) is not int or result_id not in self.saved:
            raise ValueError("Stored result unavailable. Check state before further action.")
        if type(offset) is not int or offset < 0:
            raise ValueError("Use a nonnegative character offset.")
        header = f"Stored result {result_id}. No application call.\n"
        return page(self.saved[result_id], header, offset, self.limit, "result")
