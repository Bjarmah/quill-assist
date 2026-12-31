"""Word-level diff utilities for highlighting exact edits."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import List, Tuple

# Split into words, whitespace, and punctuation so diffs stay clean and readable
_TOKEN_RE = re.compile(r"\s+|[^\s\w]|\w+")


@dataclass(frozen=True)
class DiffSpan:
    tag: str  # "equal" | "delete" | "insert"
    text: str


def tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall(text)


def compute_word_diff(original: str, revised: str) -> List[DiffSpan]:
    """Compute a readable word/punctuation-level diff between original and revised."""
    a = tokenize(original)
    b = tokenize(revised)
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    spans: List[DiffSpan] = []

    for opcode, i1, i2, j1, j2 in matcher.get_opcodes():
        if opcode == "equal":
            spans.append(DiffSpan("equal", "".join(a[i1:i2])))
        elif opcode == "delete":
            spans.append(DiffSpan("delete", "".join(a[i1:i2])))
        elif opcode == "insert":
            spans.append(DiffSpan("insert", "".join(b[j1:j2])))
        elif opcode == "replace":
            spans.append(DiffSpan("delete", "".join(a[i1:i2])))
            spans.append(DiffSpan("insert", "".join(b[j1:j2])))

    return spans


def summarize_changes(spans: List[DiffSpan]) -> Tuple[int, int]:
    """Return (deleted_words, inserted_words) counts ignoring pure whitespace."""
    deleted = 0
    inserted = 0
    for sp in spans:
        if sp.tag == "delete":
            deleted += len(re.findall(r"\S+", sp.text))
        elif sp.tag == "insert":
            inserted += len(re.findall(r"\S+", sp.text))
    return deleted, inserted
