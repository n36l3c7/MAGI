"""Markdown chunker: sections, caps, atomic blocks, overlap and boundary stability."""

import random

import pytest

from magi.melchior.chunker import (
    ChunkDraft,
    chunk_hash,
    chunk_markdown,
    embedding_text,
    simple_token_count,
)

count = simple_token_count
WORDS = (
    "alpha beta gamma delta host server attack lateral movement credential dump "
    "firewall rule beacon payload registry persistence token session proxy"
).split()


def sentence(rng: random.Random, n: int) -> str:
    return " ".join(rng.choice(WORDS) for _ in range(n)).capitalize() + "."


def paragraph(rng: random.Random, sentences: int = 4) -> str:
    return " ".join(sentence(rng, rng.randint(8, 20)) for _ in range(sentences))


def long_doc(seed: int = 7, paragraphs: int = 60) -> str:
    rng = random.Random(seed)
    body = "\n\n".join(paragraph(rng) for _ in range(paragraphs))
    return f"# Incident\n\nShort intro.\n\n## Timeline\n\n{body}\n\n## Lessons\n\nKeep logs."


def hashes(drafts: list[ChunkDraft]) -> list[str]:
    return [d.content_hash for d in drafts]


def test_empty_and_blank_text_give_no_chunks() -> None:
    assert chunk_markdown("", count) == []
    assert chunk_markdown("  \n\n \t\n", count) == []


def test_sections_carry_heading_paths() -> None:
    text = (
        "Preamble line.\n\n# Report\n\n## Summary\n\nAll good.\n\n"
        "### Detail\n\nMore.\n\n## Actions\n\nDo things.\n\n# Annex\n\nExtra."
    )
    drafts = chunk_markdown(text, count)
    assert [(d.heading_path, d.content) for d in drafts] == [
        ("", "Preamble line."),
        # A heading with no body of its own is carried into its first child.
        ("Report > Summary", "# Report\n\n## Summary\n\nAll good."),
        ("Report > Summary > Detail", "### Detail\n\nMore."),
        ("Report > Actions", "## Actions\n\nDo things."),
        ("Annex", "# Annex\n\nExtra."),
    ]


def test_heading_alone_at_the_end_or_before_a_sibling_stands_alone() -> None:
    drafts = chunk_markdown("# One\n\n# Two\n\ntext\n\n## Tail ##", count)
    assert [(d.heading_path, d.content) for d in drafts] == [
        ("One", "# One"),
        ("Two", "# Two\n\ntext"),
        ("Two > Tail", "## Tail ##"),
    ]


def test_hash_covers_content_and_heading_path() -> None:
    a = chunk_markdown("# A\n\nsame text", count)[0]
    b = chunk_markdown("# B\n\nsame text", count)[0]
    assert a.content_hash == chunk_hash("A", "# A\n\nsame text")
    assert a.content_hash != b.content_hash
    # Normalization: line endings, trailing spaces and blank runs do not matter.
    c = chunk_markdown("# A  \r\n\r\n\r\n\r\nsame text   \r\n", count)[0]
    assert c.content_hash == a.content_hash


def test_deterministic() -> None:
    text = long_doc()
    assert hashes(chunk_markdown(text, count)) == hashes(chunk_markdown(text, count))


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_long_sections_respect_the_cap_and_target(seed: int) -> None:
    drafts = chunk_markdown(long_doc(seed), count)
    timeline = [d for d in drafts if d.heading_path == "Incident > Timeline"]
    assert len(timeline) > 5
    for d in drafts:
        assert d.token_count <= 480
        assert d.token_count == count(embedding_text(d.heading_path, d.content))
    average = sum(d.token_count for d in timeline[:-1]) / (len(timeline) - 1)
    assert 250 <= average <= 480


def test_a_section_that_fits_the_cap_is_one_chunk() -> None:
    rng = random.Random(3)
    body = "\n\n".join(paragraph(rng) for _ in range(6))
    assert 350 < count(body) < 470
    drafts = chunk_markdown(f"# S\n\n{body}", count)
    assert len(drafts) == 1 and drafts[0].overlap_chars == 0


def test_split_sections_overlap_with_the_previous_chunk() -> None:
    drafts = [d for d in chunk_markdown(long_doc(), count) if d.heading_path.endswith("Timeline")]
    with_overlap = [d for d in drafts[1:] if d.overlap_chars]
    assert with_overlap, "size splits should start with a short overlap"
    for prev, d in zip(drafts, drafts[1:], strict=False):
        if d.overlap_chars:
            repeated = d.content[: d.overlap_chars].strip()
            assert repeated and repeated in prev.content.replace("\n", " ")
            assert count(repeated) <= 48
    assert drafts[0].overlap_chars == 0


def test_code_blocks_and_tables_are_not_split_when_they_fit() -> None:
    rng = random.Random(11)
    code = (
        "```python\n"
        + "\n".join(f"line_{i} = {i}" for i in range(40))
        + "\n\n\n# not a heading\n```"
    )
    table = "| a | b |\n|---|---|\n" + "\n".join(f"| {i} | v{i} |" for i in range(30))
    parts = [paragraph(rng) for _ in range(12)]
    parts.insert(4, code)
    parts.insert(9, table)
    drafts = chunk_markdown("# S\n\n" + "\n\n".join(parts), count)
    assert sum(code in d.content for d in drafts) == 1
    assert sum(table in d.content for d in drafts) == 1
    # A "# ..." line inside a fence is code, not a heading.
    assert all(d.heading_path == "S" for d in drafts)


def test_oversized_blocks_are_split_within_the_cap() -> None:
    code = "```sh\n" + "\n".join(f"echo step {i} done here now" for i in range(400)) + "\n```"
    table = "| k | v |\n|---|---|\n" + "\n".join(f"| key{i} | value {i} x |" for i in range(400))
    prose = " ".join(f"Word{i} is here." for i in range(1500))
    blob = "x" * 20000  # one token for the fake counter, but tested with a char counter below
    drafts = chunk_markdown(f"# Big\n\n{code}\n\n{table}\n\n{prose}\n\n{blob}", count)
    assert all(d.token_count <= 480 for d in drafts)
    code_pieces = [d for d in drafts if "echo step" in d.content]
    assert len(code_pieces) > 1
    assert all(d.content.count("```") % 2 == 0 for d in code_pieces)  # fences re-wrapped
    table_pieces = [d for d in drafts if "key" in d.content and "value" in d.content]
    assert len(table_pieces) > 1 and all("| k | v |" in d.content for d in table_pieces)

    def chars(s: str) -> int:
        return len(s)

    blob_drafts = chunk_markdown(f"# Big\n\n{blob}", chars, target_tokens=300, max_tokens=400)
    assert len(blob_drafts) > 1 and all(d.token_count <= 400 for d in blob_drafts)
    assert "".join(d.content for d in blob_drafts).count("x") >= len(blob)


def _changed_after_edit(paragraphs: list[str], index: int) -> tuple[int, int]:
    base = "# Report\n\n## Body\n\n" + "\n\n".join(paragraphs)
    before = chunk_markdown(base, count)
    edited = list(paragraphs)
    edited[index] = edited[index] + " An extra sentence was appended to this one."
    after = chunk_markdown("# Report\n\n## Body\n\n" + "\n\n".join(edited), count)
    return len(set(hashes(after)) - set(hashes(before))), len(before)


def test_editing_one_paragraph_in_the_middle_changes_one_or_two_chunks() -> None:
    rng = random.Random(42)
    paragraphs = [paragraph(rng) for _ in range(80)]
    for index in (5, 30, 41, 60):
        changed, total = _changed_after_edit(paragraphs, index)
        assert total >= 10
        assert 1 <= changed <= 2, (index, changed)


def test_edits_stay_local_across_a_corpus() -> None:
    """Content-defined boundaries realign quickly after an edit: over many documents and
    edit positions, nearly every edit changes at most two chunks, and none ripples far.
    (Offset-based packing would change every chunk after the edit.)"""
    results: list[int] = []
    for seed in range(12):
        rng = random.Random(seed)
        paragraphs = [paragraph(rng, rng.randint(1, 6)) for _ in range(80)]
        for index in range(0, 80, 9):
            changed, total = _changed_after_edit(paragraphs, index)
            assert total >= 8
            results.append(changed)
    assert all(1 <= n <= 6 for n in results), max(results)
    assert sum(n <= 2 for n in results) / len(results) >= 0.85
    assert sum(results) / len(results) <= 1.6


def test_appending_changes_only_the_tail() -> None:
    rng = random.Random(5)
    base = "# Notes\n\n" + "\n\n".join(paragraph(rng) for _ in range(50))
    before = chunk_markdown(base, count)
    after = chunk_markdown(base + "\n\n" + paragraph(rng), count)
    old = set(hashes(before))
    changed = [i for i, d in enumerate(after) if d.content_hash not in old]
    assert changed and min(changed) >= len(before) - 1  # only the last chunk(s)


def test_editing_another_section_never_touches_this_one() -> None:
    text = long_doc()
    before = chunk_markdown(text, count)
    after = chunk_markdown(text.replace("Keep logs.", "Keep logs for a year."), count)
    changed = set(hashes(after)) - set(hashes(before))
    assert len(changed) == 1
    assert [d for d in after if d.content_hash in changed][0].heading_path == "Incident > Lessons"


def test_invalid_parameters() -> None:
    with pytest.raises(ValueError):
        chunk_markdown("x", count, target_tokens=500, max_tokens=480)
    with pytest.raises(ValueError):
        chunk_markdown("x", count, max_tokens=8)
