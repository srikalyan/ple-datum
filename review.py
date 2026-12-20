"""Link the reviewer's findings to fresh observations in this review."""

import json
import posixpath
import re

from delivery import project_path

HEADER = re.compile(r"(CLEAR|ISSUE|FORMAT)\s+([RS][1-9]\d*)(?:\s+(R\d+))?")


def _verdict_line(text: str, output: str) -> bool:
    if HEADER.fullmatch(text.upper()) or re.fullmatch(r"INCONCLUSIVE(?:[.:].*)?", text.upper()):
        return True
    # A reviewer can also name the actual file instead of its receipt.
    parts = text.split(maxsplit=1)
    return (
        len(parts) == 2
        and parts[0].upper() == "CLEAR"
        and parts[1] in (output, posixpath.basename(output))
    )


def _second_decision(finding: str, output: str) -> bool:
    """Ignore indented examples and closed code fences when checking for competing verdicts."""
    fence = ""
    hidden = False
    after_blank = True
    for line in finding.splitlines():
        if after_blank and line.startswith(("    ", "\t")):
            continue
        text = line.strip()
        after_blank = not text
        if fence:
            if text.startswith(fence) and not text.strip(fence[0]):
                fence = ""
                hidden = False
            else:
                hidden = hidden or _verdict_line(text, output)
            continue
        if match := re.match(r"`{3,}|~{3,}", text):
            if text.startswith("~") or "`" not in text[match.end() :]:
                fence = match[0]
            continue
        if _verdict_line(text, output):
            return True
    return hidden


class Review:
    def __init__(self, directory: str, targets: list[str], excluded=()):
        self.directory = directory
        self.targets = {self.absolute(path) for path in targets}
        self.excluded = self.targets.union(self.absolute(path) for path in excluded)
        self.reads = {"R0": "project brief"}
        self.turns: dict[str, int] = {}

    def absolute(self, path: str) -> str:
        return project_path(self.directory, path)

    def record(self, observation, *, turn=0, structural=False):
        refs = {}
        restricted = []
        for path in observation.sources:
            ref = f"{'S' if structural else 'R'}{len(self.reads)}"
            refs[ref] = self.reads[ref] = path
            self.turns[ref] = turn
            key = self.absolute(path)
            if not structural and key in self.excluded and key not in self.targets:
                restricted.append(ref)
        if refs:
            observation.text += "\nReview references " + json.dumps(refs, ensure_ascii=False)
        if restricted:
            observation.text += (
                f"\n{', '.join(restricted)} may have been written or copied during this task. "
                "Use an independent source for a finding or report INCONCLUSIVE."
            )

    def decision(self, answer: str, *, first=0) -> str | None:
        """None requests clarification. Empty text preserves the draft."""
        answer = answer.strip()
        if re.match(r"INCONCLUSIVE\b", answer, re.IGNORECASE):
            return ""
        status, _, finding = answer.partition("\n")
        match = HEADER.fullmatch(status.strip().upper())
        if not match:
            return None
        outcome, candidate, source = match.groups()
        if self.turns.get(candidate, -1) < first or candidate.startswith("S") != (
            outcome == "FORMAT"
        ):
            return None
        output = self.reads[candidate]
        if self.absolute(output) not in self.targets or _second_decision(finding, output):
            return None
        if outcome == "CLEAR":
            return "CLEAR" if not source else None
        if source not in self.reads or not finding.strip():
            return None
        if source != "R0" and (
            self.turns[source] < first or self.absolute(self.reads[source]) in self.excluded
        ):
            return None
        refs = {candidate: output, source: self.reads[source]}
        return f"Review references {json.dumps(refs, ensure_ascii=False)}\n{answer}"
