"""Author a new text-only Word document before handing it to the task."""

import asyncio
import hashlib
import io
import posixpath
import re
import secrets

import taskbridge
from docx import Document
from docx.shared import Inches, Pt, RGBColor
from evidence import first_visible


def document(content: str) -> bytes:
    if not isinstance(content, str):
        raise TypeError("DOCX needs plain text")
    if not content.strip() or content.lstrip().startswith(("<?xml", "<w:document")):
        raise ValueError("Supply nonblank plain text, not package XML")
    if len(content) > 250_000:
        raise ValueError("DOCX text limit is 250,000 characters")
    normalized = re.sub(r"\r\n?|[\x85\u2028\u2029]", "\n", content)
    lines = normalized.removesuffix("\n").split("\n")
    if len(lines) > 4000:
        raise ValueError("DOCX paragraph limit is 4,000")

    doc = Document()
    doc.core_properties.author = ""
    doc.core_properties.comments = ""
    page = doc.sections[0]
    page.left_margin = page.right_margin = Inches(0.9)
    page.top_margin = page.bottom_margin = Inches(0.8)
    for level, size in enumerate([11, 18, 14, 12]):
        style = doc.styles[f"Heading {level}" if level else "Normal"]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("124F59" if level else "1F3038")
        style.paragraph_format.space_after = Pt(6 if level else 4)
        style.paragraph_format.widow_control = True

    expected = []
    for line in lines:
        heading = re.fullmatch(r"(#{1,3}) (\S.*)", line)
        if heading:
            line = heading[2]
            doc.add_heading(line, level=len(heading[1]))
        else:
            doc.add_paragraph(line)
        expected.append(line)
    if not any(first_visible(line) is not None for line in expected):
        raise ValueError("DOCX needs visible body text")
    stream = io.BytesIO()
    doc.save(stream)
    stream.seek(0)
    if [p.text for p in Document(stream).paragraphs] != expected:
        raise ValueError("DOCX did not preserve the supplied paragraphs")
    return stream.getvalue()


class WordWriter:
    """Allow revisions only to our own last verified draft in this session."""

    def __init__(self, session, publish):
        self.session = session
        self.publish = publish
        self.verified: dict[str, str] = {}
        self.uncertain: dict[str, str] = {}

    async def _recheck(self, key, path):
        """A lost receipt can leave the draft installed. Verify before retrying."""
        if key not in self.uncertain:
            return
        try:
            current = await self.session.read_file(path)
        except taskbridge.TaskError:
            # May be absent. Publication independently protects any nonempty file.
            return
        digest = self.uncertain.pop(key)
        if hashlib.sha256(current).hexdigest() == digest:
            self.verified[key] = digest

    async def write(self, path: str, content: str, append: bool) -> int:
        if append:
            raise ValueError(
                "DOCX requires a whole document. Use project tools to edit a template."
            )
        if "\0" in path or len(path.encode()) >= 4096:
            raise ValueError("Invalid DOCX destination")
        data = await asyncio.to_thread(document, content)
        key = posixpath.normpath(posixpath.join(self.session.workdir, path))
        await self._recheck(key, path)
        digest = hashlib.sha256(data).hexdigest()
        upload = "/tmp/.datum-word-" + secrets.token_hex(16)
        await self.session.write_file(upload, data)
        self.uncertain[key] = digest
        try:
            result = await self.publish(
                ["--docx", path, upload, digest, self.verified.get(key, "")], 15
            )
            if not result.startswith("exit 0\n"):
                if "timed out" not in result.partition("\n")[0]:
                    del self.uncertain[key]
                raise ValueError(f"Check DOCX state before retrying. {result}")
            issued = await self.session.read_file(path)
        except taskbridge.TaskError as error:
            raise ValueError(
                "DOCX may have been issued. Inspect the file before retrying."
            ) from error
        del self.uncertain[key]
        if issued != data:
            raise ValueError(
                "DOCX readback mismatch. The file may have changed. Inspect it before retrying."
            )
        self.verified[key] = digest
        return len(data)
