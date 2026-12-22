"""Robust Tamil/English/numeric Bible reference parser."""

from __future__ import annotations

import re

from tamil_bible_mcp.books_data import BOOKS_BY_ID, CANONICAL_BOOKS, CanonicalBook
from tamil_bible_mcp.text_utils import normalize_nfc

_VERSE_ID_RE = re.compile(r"^(\d{8})$")
# Matches: "<book> <chapter>" or "<book> <chapter>:<verse>" or "<book> <chapter>:<v1>-<v2>"
# Also accepts '.' as chapter:verse separator and en/em dash for ranges.
_REF_RE = re.compile(
    r"^\s*(?P<book>.+?)\s+(?P<chapter>\d{1,3})"
    r"(?:\s*[:.]\s*(?P<v_start>\d{1,3})(?:\s*[-–—]\s*(?P<v_end>\d{1,3}))?)?\s*$"
)
_COMPACT_KEY_RE = re.compile(r"[\s._-]+")


def _norm_key(value: str) -> str:
    nfc = normalize_nfc(value).strip().lower()
    return _COMPACT_KEY_RE.sub("", nfc)


def _build_lookup_map() -> dict[str, int]:
    mapping: dict[str, int] = {}
    for b in CANONICAL_BOOKS:
        keys = [
            b.code,
            b.name_ta,
            b.name_en,
            b.abbr_ta,
            b.abbr_en,
            *b.aliases,
        ]
        for k in keys:
            nk = _norm_key(k)
            if nk and nk not in mapping:
                mapping[nk] = b.book_id
    return mapping


_BOOK_ALIAS_MAP: dict[str, int] = _build_lookup_map()

# Obadiah, Philemon, 2 John, 3 John, Jude
_SINGLE_CHAPTER_BOOK_IDS = frozenset({31, 66, 72, 73, 74})


def format_verse_id(book_id: int, chapter: int, verse: int) -> str:
    """Format canonical 8-digit BBCCCVVV identifier."""
    return f"{book_id:02d}{chapter:03d}{verse:03d}"


def resolve_book(book_ref: str | int) -> CanonicalBook | None:
    """Resolve a Tamil name, English name, abbreviation, code, or numeric ID to a book."""
    if isinstance(book_ref, int):
        return BOOKS_BY_ID.get(book_ref)
    cleaned = book_ref.strip()
    if cleaned.isdigit():
        return BOOKS_BY_ID.get(int(cleaned))
    key = _norm_key(cleaned)
    book_id = _BOOK_ALIAS_MAP.get(key)
    if book_id is not None:
        return BOOKS_BY_ID[book_id]
    # Try unique prefix match for longer Tamil/English names (min 3 chars)
    if len(key) >= 3:
        matches = {
            bid for alias, bid in _BOOK_ALIAS_MAP.items() if alias.startswith(key)
        }
        if len(matches) == 1:
            return BOOKS_BY_ID[next(iter(matches))]
    return None


def parse_reference(
    raw_ref: str,
) -> tuple[CanonicalBook, int, int | None, int | None] | None:
    """Parse a citation string into (book, chapter, verse_start, verse_end).

    Supports:
    - 8-digit verse_id: "01001001", "49005003"
    - Tamil citations: "தொநூ 1:1", "மத் 5:3-12", "யோவான் 3:16", "திபா 23"
    - English citations: "Gen 1:1", "John 3:16", "1 Cor 13:4-8", "Psalm 23"
    - Prologue chapter 0: "சீரா 0:1", "Sir 0:1"
    """
    text = normalize_nfc(raw_ref).strip()
    if not text:
        return None

    m_id = _VERSE_ID_RE.match(text)
    if m_id:
        vid = m_id.group(1)
        book_id = int(vid[0:2])
        chapter = int(vid[2:5])
        verse = int(vid[5:8])
        book = BOOKS_BY_ID.get(book_id)
        if book is None:
            return None
        return (book, chapter, verse, verse)

    m = _REF_RE.match(text)
    if not m:
        # Handle single-chapter books referenced as e.g. "யூதா 3" or bare book name -> ch 1
        return None

    book = resolve_book(m.group("book"))
    if book is None:
        return None

    chapter = int(m.group("chapter"))
    v_start_s = m.group("v_start")
    v_end_s = m.group("v_end")

    v_start = int(v_start_s) if v_start_s is not None else None
    v_end = int(v_end_s) if v_end_s is not None else v_start

    if v_start is None and chapter > 1 and book.book_id in _SINGLE_CHAPTER_BOOK_IDS:
        v_start = v_end = chapter
        chapter = 1

    if v_start is not None and v_end is not None and v_end < v_start:
        v_start, v_end = v_end, v_start

    return (book, chapter, v_start, v_end)


def format_reference_ta(
    book: CanonicalBook,
    chapter: int,
    verse_start: int | None = None,
    verse_end: int | None = None,
) -> str:
    if verse_start is None:
        return f"{book.abbr_ta} {chapter}"
    if verse_end is None or verse_end == verse_start:
        return f"{book.abbr_ta} {chapter}:{verse_start}"
    return f"{book.abbr_ta} {chapter}:{verse_start}-{verse_end}"


def format_reference_en(
    book: CanonicalBook,
    chapter: int,
    verse_start: int | None = None,
    verse_end: int | None = None,
) -> str:
    if verse_start is None:
        return f"{book.abbr_en} {chapter}"
    if verse_end is None or verse_end == verse_start:
        return f"{book.abbr_en} {chapter}:{verse_start}"
    return f"{book.abbr_en} {chapter}:{verse_start}-{verse_end}"
