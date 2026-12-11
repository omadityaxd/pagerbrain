from __future__ import annotations

from pathlib import Path

import pytest

from pagerbrain.tools import ToolError
from pagerbrain.tools.docs import (
    MAX_CHUNK_CHARS,
    Bm25Index,
    DocsArgs,
    DocsTool,
    load_corpus,
    split_markdown,
    tokens,
)

ARCHITECTURE = """# Architecture

Intro text.

## Worker

### Leases

A job lease lasts 30 seconds; an expired lease is reclaimed by another worker.

```sh
# not a heading
```

## Playback

Viewers fetch HLS playlists from storage through the CDN.
"""


def test_tokens_drop_stopwords_and_fold_plurals() -> None:
    assert tokens("Why are the leases and retries expiring?") == ["lease", "retry", "expiring"]


def test_markdown_splits_by_heading_path_and_ignores_code_fences() -> None:
    chunks = split_markdown("docs/ARCHITECTURE.md", ARCHITECTURE)

    assert [(c.section, c.citation) for c in chunks] == [
        ("Architecture", "docs/ARCHITECTURE.md#architecture"),
        ("Architecture > Worker > Leases", "docs/ARCHITECTURE.md#leases"),
        ("Architecture > Playback", "docs/ARCHITECTURE.md#playback"),
    ]
    assert "# not a heading" in chunks[1].text


def test_long_sections_are_split_at_paragraphs() -> None:
    body = "\n\n".join(f"paragraph {i} " + "word " * 100 for i in range(12))

    chunks = split_markdown("x.md", f"# Long\n\n{body}")

    assert len(chunks) > 1
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    assert chunks[0].section == chunks[-1].section == "Long"


def test_bm25_ranks_the_matching_section_first() -> None:
    index = Bm25Index(split_markdown("a.md", ARCHITECTURE))

    [(best, score), *_] = index.search("expired job lease", top_k=3)

    assert best.anchor == "leases"
    assert score > 0
    assert index.search("kubernetes", top_k=3) == []


def test_corpus_loads_reelplane_docs_and_runbooks(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "ARCHITECTURE.md").write_text(ARCHITECTURE, encoding="utf-8")

    chunks = load_corpus(tmp_path)

    sources = {c.source for c in chunks}
    assert "reelplane/docs/ARCHITECTURE.md" in sources
    assert {"runbooks/jobs-and-worker.md", "runbooks/playback.md"} <= sources


def test_search_returns_cited_sections() -> None:
    tool = DocsTool(load_corpus(Path("/nonexistent")))

    out = tool.run(DocsArgs(query="worker heartbeat stale, jobs not claimed"))

    assert out.startswith("[runbooks/jobs-and-worker.md#")
    assert "(score " in out


def test_no_match_and_no_documents_are_reported() -> None:
    tool = DocsTool(split_markdown("a.md", ARCHITECTURE))

    assert tool.run(DocsArgs(query="zebra")) == "No section matches 'zebra'."
    with pytest.raises(ToolError, match="no documents loaded"):
        DocsTool([]).run(DocsArgs(query="anything"))
