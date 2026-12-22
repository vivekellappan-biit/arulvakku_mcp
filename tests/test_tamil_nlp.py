"""Unit tests for Tamil NLP normalization, marker parsing, stemming, and citations."""

from __future__ import annotations

import unicodedata

from tamil_bible_mcp.books_data import CANONICAL_BOOKS
from tamil_bible_mcp.reference_parser import parse_reference, resolve_book
from tamil_bible_mcp.text_utils import (
    expand_stem_terms,
    normalize_for_search,
    normalize_nfc,
    parse_editorial_text,
    stem_tamil_word,
)


def test_nfc_normalization_fixes_decomposed_tamil_vowel() -> None:
    # Real case from 19035027/V: ே (U+0BC7) + ா (U+0BBE) -> ோ (U+0BCB)
    decomposed = "விரும்புவே\u0bbeர்"
    assert decomposed != unicodedata.normalize("NFC", decomposed)
    normalized = normalize_nfc(decomposed)
    assert normalized == "விரும்புவோர்"
    assert unicodedata.is_normalized("NFC", normalized)


def test_parse_editorial_verse_poetry_and_markers() -> None:
    raw = "⁽கடவுள் தம் உருவில்␢ மானிடரைப்* படைத்தார்;␢ ஆணும் பெண்ணுமாக␢ படைத்தார்.⁾⒫"
    parsed = parse_editorial_text(raw, "V")
    assert parsed.has_paragraph_break is True
    assert parsed.has_poetry is True
    assert len(parsed.poetry_lines) == 4
    assert "␢" not in parsed.clean_txt
    assert "⒫" not in parsed.clean_txt
    assert "⁽" not in parsed.clean_txt
    assert "*" not in parsed.clean_txt
    assert "*" in parsed.footnote_markers
    assert "மானிடரைப்" in parsed.search_txt


def test_parse_editorial_heading_and_cross_refs() -> None:
    raw = "1. முன்னுரை⒣திருமுழுக்கு யோவானின் உரை§(மத் 3:1-12)"
    parsed = parse_editorial_text(raw, "T")
    assert parsed.has_heading_separator is True
    assert len(parsed.heading_parts) == 2
    assert parsed.cross_refs == ["மத் 3:1-12"]
    assert "§" not in parsed.clean_txt
    assert " — " in parsed.clean_txt


def test_parse_merged_range_and_placeholder() -> None:
    merged = parse_editorial_text("❮4-5❯இதனால் அவன் பொன் வேலை செய்தான்.", "V")
    assert merged.merged_range == "4-5"
    assert "❮" not in merged.clean_txt

    placeholder = parse_editorial_text("Same as above", "V")
    assert placeholder.is_placeholder is True
    assert placeholder.clean_txt == ""
    assert placeholder.search_txt == ""


def test_normalize_for_search_strips_zwnj_and_markers() -> None:
    raw = "ஆண்டவர்\u200c⒫ உம்மைக்* காப்பார்!"
    assert normalize_for_search(raw) == "ஆண்டவர் உம்மைக் காப்பார்"


def test_tamil_stemmer_handles_inflections() -> None:
    assert stem_tamil_word("கடவுளின்") == "கடவுள்"
    assert stem_tamil_word("கடவுளோடு") == "கடவுள்"
    assert stem_tamil_word("இயேசுவின்") == "இயேசு"
    assert stem_tamil_word("இயேசுவை") == "இயேசு"
    assert stem_tamil_word("மனிதர்களின்") in ("மனிதர்", "மனிதர்கள")
    # Sandhi-doubled suffix should not leave trailing hard consonant
    expanded = expand_stem_terms("இயேசுவைக்")
    assert any("இயேசு" in term for term in expanded)


def test_all_75_books_resolve() -> None:
    assert len(CANONICAL_BOOKS) == 75
    for b in CANONICAL_BOOKS:
        assert resolve_book(b.book_id) == b
        assert resolve_book(b.code) == b
        assert resolve_book(b.name_ta) == b
        assert resolve_book(b.name_en) == b
        assert resolve_book(b.abbr_ta) == b
        assert resolve_book(b.abbr_en) == b


def test_reference_parser_tamil_english_numeric() -> None:
    p1 = parse_reference("மத் 5:3-12")
    assert p1 is not None and p1[0].book_id == 49 and p1[1:] == (5, 3, 12)

    p2 = parse_reference("தொநூ 1:1")
    assert p2 is not None and p2[0].book_id == 1 and p2[1:] == (1, 1, 1)

    p3 = parse_reference("1 Cor 13:4-8")
    assert p3 is not None and p3[0].book_id == 55 and p3[1:] == (13, 4, 8)

    p4 = parse_reference("Psalm 23")
    assert p4 is not None and p4[0].book_id == 19 and p4[1:] == (23, None, None)

    p5 = parse_reference("01001001")
    assert p5 is not None and p5[0].book_id == 1 and p5[1:] == (1, 1, 1)

    p6 = parse_reference("சீரா 0:1")
    assert p6 is not None and p6[0].book_id == 44 and p6[1:] == (0, 1, 1)

    assert parse_reference("nonexistent 1:1") is None
    assert parse_reference("") is None
