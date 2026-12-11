"""Load the CX-owned markdown: knowledge docs (what the agent knows) and procedures (how it acts).

Policy numbers in the docs are written as {{placeholders}} and filled from bookly/policy.toml,
the same values the code enforces. What the agent says and what code does stay on the same numbers.

load_knowledge() returns every doc today. If retrieval gets added later, it goes behind this function.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from bookly import policy
from bookly.config import KNOWLEDGE_DIR, PROCEDURES_DIR

_PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")


class TemplateError(ValueError):
    pass


@dataclass(frozen=True)
class Section:
    doc: str      # e.g. "Returns and refunds"
    heading: str  # e.g. "Return window"
    text: str

    @property
    def id(self) -> str:
        return f"{self.doc} > {self.heading}"


@dataclass(frozen=True)
class Doc:
    name: str   # file stem, e.g. "returns_refunds"
    title: str  # first "# " heading
    text: str   # rendered markdown

    def sections(self) -> list[Section]:
        """Split on '## ' headings. Sections are what the agent cites and what retrieval would return."""
        out = []
        for block in re.split(r"(?m)^## ", self.text)[1:]:
            heading, _, body = block.partition("\n")
            out.append(Section(self.title, heading.strip(), body.strip()))
        return out


# One source of truth: {{return_window_days}} in a help page becomes the same number policy.py
# enforces, because both read policy.toml. A misspelled placeholder fails loudly, never reaching a customer.
def render(text: str, values: dict[str, str]) -> str:
    def sub(m: re.Match) -> str:
        key = m.group(1)
        if key not in values:
            raise TemplateError(f"Unknown placeholder {{{{{key}}}}}. Known: {', '.join(sorted(values))}")
        return values[key]

    return _PLACEHOLDER.sub(sub, text)


# Reads every .md in a folder (knowledge/ or procedures/) and fills in the policy numbers.
def _load_dir(path: Path) -> list[Doc]:
    values = policy.SETTINGS.template_values()
    docs = []
    for f in sorted(path.glob("*.md")):
        text = render(f.read_text(), values)
        title = next((line[2:].strip() for line in text.splitlines() if line.startswith("# ")), f.stem)
        docs.append(Doc(name=f.stem, title=title, text=text))
    return docs


def load_procedures() -> list[Doc]:
    return _load_dir(PROCEDURES_DIR)


def all_knowledge() -> list[Doc]:
    return _load_dir(KNOWLEDGE_DIR)


# Talking point: this ignores the question and returns every doc. The help pages plus the playbooks
# are about 2,500 words, so they fit in the prompt and stay cached. With hundreds of articles, search
# (RAG) would go inside this one function and nothing else would change.
def load_knowledge(question: str | None = None) -> list[Doc]:
    """What the agent gets to read. Full context: every doc, every time, regardless of the question."""
    return all_knowledge()
