"""`docs`: retrieval over Reelplane's docs and Pagerbrain's runbooks, with citations.

Documents are split at Markdown headings (long sections again at paragraphs), and ranked with
BM25. Why BM25 rather than embeddings: the corpus is a few hundred chunks of technical prose
where exact terms matter (`lease_expires_at`, `SKIP LOCKED`, `CRON_SECRET`); it needs no model,
no API call and no index build, and the same query always gives the same answer, which keeps
evals reproducible. Each hit names its file and section, so a report can cite it.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, Field

from pagerbrain.tools.base import Tool, ToolError

REELPLANE_DOCS = (
    "README.md",
    "docs/ARCHITECTURE.md",
    "docs/KNOWN-ISSUES.md",
    "docs/DEPLOY.md",
    "docs/BENCHMARKS.md",
)
MAX_CHUNK_CHARS = 1800
SHOWN_CHARS = 1200
_K1, _B = 1.5, 0.75
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
_WORD = re.compile(r"[a-z0-9_]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
        "what",
        "when",
        "why",
        "how",
        "does",
        "do",
        "which",
    ]
)


def tokens(text: str) -> list[str]:
    out = []
    for word in _WORD.findall(text.lower()):
        if word in _STOP or len(word) < 2:
            continue
        # Light plural folding: "leases" ~ "lease", "retries" ~ "retry".
        if len(word) > 4 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        out.append(word)
    return out


def _anchor(heading: str) -> str:
    return re.sub(r"[^a-z0-9 -]", "", heading.lower()).strip().replace(" ", "-")


@dataclass(frozen=True, slots=True)
class Chunk:
    source: str
    section: str
    anchor: str
    text: str

    @property
    def citation(self) -> str:
        return f"{self.source}#{self.anchor}" if self.anchor else self.source


def split_markdown(source: str, markdown: str) -> list[Chunk]:
    """Sections by heading (with their heading path), long ones split at paragraphs."""
    chunks: list[Chunk] = []
    path: list[str] = []
    lines: list[str] = []

    def flush() -> None:
        body = "\n".join(lines).strip()
        lines.clear()
        if not body:
            return
        section = " > ".join(path) or source
        anchor = _anchor(path[-1]) if path else ""
        for piece in _paragraph_pieces(body):
            chunks.append(Chunk(source, section, anchor, piece))

    in_code = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        match = None if in_code else _HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            path[:] = [*path[: level - 1], match.group(2)]
            continue
        lines.append(line)
    flush()
    return chunks


def _paragraph_pieces(body: str) -> list[str]:
    if len(body) <= MAX_CHUNK_CHARS:
        return [body]
    pieces: list[str] = []
    current = ""
    for paragraph in body.split("\n\n"):
        if current and len(current) + len(paragraph) + 2 > MAX_CHUNK_CHARS:
            pieces.append(current)
            current = ""
        current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        pieces.append(current)
    return [p[:MAX_CHUNK_CHARS] for p in pieces]


class Bm25Index:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        # The section path counts twice: a heading says what a section is about.
        self._docs = [Counter(tokens(f"{c.section} {c.section} {c.text}")) for c in chunks]
        self._lengths = [sum(d.values()) for d in self._docs]
        self._avg = sum(self._lengths) / len(self._lengths) if self._lengths else 0.0
        df: Counter[str] = Counter()
        for doc in self._docs:
            df.update(doc.keys())
        n = len(self._docs)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, top_k: int) -> list[tuple[Chunk, float]]:
        terms = set(tokens(query))
        scored = []
        for chunk, doc, length in zip(self.chunks, self._docs, self._lengths, strict=True):
            score = 0.0
            for term in terms:
                freq = doc.get(term, 0)
                if freq:
                    norm = freq + _K1 * (1 - _B + _B * length / self._avg)
                    score += self._idf[term] * freq * (_K1 + 1) / norm
            if score > 0:
                scored.append((chunk, score))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


def load_corpus(reelplane_dir: Path, runbooks_dir: Path | None = None) -> list[Chunk]:
    """Reelplane's docs (those that exist) plus every runbook."""
    chunks: list[Chunk] = []
    for relative in REELPLANE_DOCS:
        path = reelplane_dir / relative
        if path.is_file():
            chunks += split_markdown(f"reelplane/{relative}", path.read_text(encoding="utf-8"))
    runbooks = runbooks_dir or Path(str(resources.files("pagerbrain") / "runbooks"))
    if runbooks.is_dir():
        for path in sorted(runbooks.glob("*.md")):
            chunks += split_markdown(f"runbooks/{path.name}", path.read_text(encoding="utf-8"))
    return chunks


class DocsArgs(BaseModel):
    query: str = Field(min_length=3, max_length=300, description="What to look up, in words.")
    top_k: int = Field(default=4, ge=1, le=6)


class DocsTool(Tool[DocsArgs]):
    name: ClassVar[str] = "docs"
    live: ClassVar[bool] = False
    description: ClassVar[str] = (
        "Search Reelplane's architecture, known issues, deploy and benchmark docs, and the "
        "on-call runbooks. Returns the best-matching sections with their source. Use it to "
        "form hypotheses (how a component is meant to work, which failures are known)."
    )
    args_model = DocsArgs

    def __init__(self, chunks: list[Chunk]) -> None:
        self._index = Bm25Index(chunks)

    def run(self, args: DocsArgs) -> str:
        if not self._index.chunks:
            raise ToolError("no documents loaded (is REELPLANE_DIR set?)")
        hits = self._index.search(args.query, args.top_k)
        if not hits:
            return f"No section matches {args.query!r}."
        parts = []
        for chunk, score in hits:
            text = chunk.text if len(chunk.text) <= SHOWN_CHARS else f"{chunk.text[:SHOWN_CHARS]}…"
            parts.append(f"[{chunk.citation}] {chunk.section} (score {score:.1f})\n{text}")
        return "\n\n---\n\n".join(parts)
