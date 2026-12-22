"""Tamil Unicode normalization, editorial marker parsing, and morphological stemming."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

# Editorial Unicode markers discovered in t_mybibleview.sql
PARA_MARK = "\u2422"  # ␢ blank/poetry line break
PARAGRAPH_END = "\u24ab"  # ⒫ end of paragraph
HEADING_SEP = "\u24a3"  # ⒣ heading separator
TEXT_MARK = "\u24af"  # ⒯ inline text/section start
DAGGER = "\u2020"  # †

SUP_PAREN_RE = re.compile(r"[\u207d\u207e\u208d\u208e\u2983\u2984\u2985\u2986]")
CIRCLED_ALPHA_RE = re.compile(r"[\u249c-\u24a2\u24ab\u24af]")  # ⒜-⒢, ⒫, ⒯
MERGED_RANGE_RE = re.compile(r"\u276e([^\u276f]+)\u276f")  # ❮4-5❯
CROSS_REF_PAREN_RE = re.compile(r"\u00a7\s*\(([^)]*)\)")  # §(மத் 3:1-12)
CROSS_REF_BARE_RE = re.compile(r"\u00a7([^\u24a3\u24ab]+)")
FOOTNOTE_BRACKET_RE = re.compile(r"\[(?:\*+|[a-zA-Z])\]")
ASTERISK_RE = re.compile(r"\*+")
STRAY_LATIN_NOTE_RE = re.compile(r"(?<=\s)[a-z](?=\s)")
MULTI_SPACE_RE = re.compile(r"\s+")
ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")

TAMIL_WORD_RE = re.compile(r"[\u0b80-\u0bff]+")
SEARCH_PUNCT_RE = re.compile(r"[^\w\u0b80-\u0bff\s]+", re.UNICODE)

# Pulli / Virama and common Tamil vowel signs used by the rule-based stemmer
PULLI = "\u0bcd"
TAMIL_CONSONANTS = frozenset(chr(cp) for cp in range(0x0B95, 0x0BBA))
TAMIL_VOWEL_SIGNS = frozenset(chr(cp) for cp in range(0x0BBE, 0x0BCD))

# Ordered longest-first suffix stripping rules for Tamil agglutinative forms.
# Tuples are (suffix, replacement_to_append_if_ends_with_consonant).
# Only applied when the resulting stem retains sufficient Tamil content.
_SUFFIX_RULES: tuple[tuple[str, str], ...] = (
    # Postpositional & multi-case compounds
    ("உடையவர்களை", ""),
    ("உடையவர்கள்", ""),
    ("உடையவனுக்கு", ""),
    ("உடையவன்", ""),
    ("உடைய", ""),
    ("இலிருந்து", ""),
    ("இடமிருந்து", ""),
    ("அருகிலிருந்து", ""),
    ("களிலிருந்து", ""),
    ("களுக்காக", ""),
    ("களுக்கான", ""),
    ("களுடைய", ""),
    ("களுக்கு", ""),
    ("களோடு", ""),
    ("களுடன்", ""),
    ("களால்", ""),
    ("களில்", ""),
    ("களைக்", ""),
    ("களைப்", ""),
    ("களைச்", ""),
    ("களைத்", ""),
    ("களை", ""),
    ("களின்", ""),
    ("க்காக", ""),
    ("க்கான", ""),
    ("க்குக்", ""),
    ("க்குப்", ""),
    ("க்குச்", ""),
    ("க்குத்", ""),
    ("க்கு", ""),
    ("இடத்தில்", ""),
    ("இடத்திற்கு", ""),
    ("இடம்", ""),
    ("ஆகியோரின்", ""),
    ("ஆகியோர்", ""),
    ("ஆகிய", ""),
    ("ஆனவர்", ""),
    ("ஆனது", ""),
    ("ஆகக்", ""),
    ("ஆகப்", ""),
    ("ஆக", ""),
    ("ஆனால்", ""),
    ("உடன்", ""),
    ("ஓடும்", ""),
    ("ஓடு", ""),
    ("உம்", ""),
    ("கள்", ""),
    ("மார்", ""),
    ("இல்", ""),
    ("இன்", ""),
    ("ஆல்", ""),
    ("ஐக்", ""),
    ("ஐப்", ""),
    ("ஐச்", ""),
    ("ஐத்", ""),
    ("வைக்", ""),
    ("வைப்", ""),
    ("வைச்", ""),
    ("வைத்", ""),
    ("வை", ""),
    ("யைக்", ""),
    ("யைப்", ""),
    ("யைச்", ""),
    ("யைத்", ""),
    ("யை", ""),
    ("த்தைக்", ""),
    ("த்தைப்", ""),
    ("த்தைச்", ""),
    ("த்தைத்", ""),
    ("த்தை", ""),
    ("த்தின்", ""),
    ("த்திற்கு", ""),
    ("த்தால்", ""),
    ("த்தில்", ""),
    ("த்தோடு", ""),
    ("த்துடன்", ""),
    ("த்து", ""),
    ("வின்", ""),
    ("வுக்கு", ""),
    ("வுடன்", ""),
    ("வோடு", ""),
    ("வால்", ""),
    ("வில்", ""),
    ("விடம்", ""),
    ("யின்", ""),
    ("யுக்கு", ""),
    ("யுடன்", ""),
    ("யோடு", ""),
    ("யால்", ""),
    ("யில்", ""),
    ("யிடம்", ""),
    ("ின்", ""),
    ("ில்", ""),
    ("ால்", ""),
    ("ோடு", ""),
    ("ுடன்", ""),
    ("ிடம", ""),
    ("ிடம்", ""),
    ("ுக்கு", ""),
    ("ைக்", ""),
    ("ைப்", ""),
    ("ைச்", ""),
    ("ைத்", ""),
    ("ை", ""),
    ("ே", ""),
    ("ோ", ""),
    ("ா", ""),
)

# Common sandhi doubling consonants at word end (வல்லினம் மிகுதல்)
_SANDHI_ENDINGS = ("க்", "ச்", "த்", "ப்")


@dataclass(slots=True)
class ParsedEditorialText:
    """Structured extraction from raw t_mybibleview `txt`."""

    clean_txt: str
    search_txt: str
    has_paragraph_break: bool = False
    has_poetry: bool = False
    poetry_lines: list[str] = field(default_factory=list)
    has_heading_separator: bool = False
    heading_parts: list[str] = field(default_factory=list)
    merged_range: str | None = None
    footnote_markers: list[str] = field(default_factory=list)
    cross_refs: list[str] = field(default_factory=list)
    is_placeholder: bool = False


def normalize_nfc(text: str) -> str:
    """Normalize text to Unicode NFC (fixes decomposed Tamil vowel signs like ே+ா -> ோ)."""
    return unicodedata.normalize("NFC", text)


def normalize_for_search(text: str) -> str:
    """Produce a clean, NFC-normalized, punctuation-light string for FTS5 indexing & queries."""
    nfc = normalize_nfc(text)
    no_zw = ZERO_WIDTH_RE.sub("", nfc)
    # Remove editorial symbols that sit adjacent to Tamil words
    no_marks = CIRCLED_ALPHA_RE.sub(" ", no_zw)
    no_marks = SUP_PAREN_RE.sub("", no_marks)
    no_marks = no_marks.replace(PARA_MARK, " ").replace(HEADING_SEP, " ").replace(DAGGER, " ")
    no_marks = MERGED_RANGE_RE.sub(" ", no_marks)
    no_marks = FOOTNOTE_BRACKET_RE.sub(" ", no_marks)
    no_marks = ASTERISK_RE.sub(" ", no_marks)
    no_marks = CROSS_REF_PAREN_RE.sub(" ", no_marks)
    no_marks = no_marks.replace("\u00a7", " ")
    cleaned = SEARCH_PUNCT_RE.sub(" ", no_marks)
    return MULTI_SPACE_RE.sub(" ", cleaned).strip()


def _clean_segment(seg: str) -> str:
    """Strip inline editorial markers from a line/segment while keeping natural punctuation."""
    s = normalize_nfc(seg)
    s = ZERO_WIDTH_RE.sub("", s)
    s = MERGED_RANGE_RE.sub("", s)
    s = CROSS_REF_PAREN_RE.sub("", s)
    s = s.replace("\u00a7", "")
    s = FOOTNOTE_BRACKET_RE.sub("", s)
    s = ASTERISK_RE.sub("", s)
    s = s.replace(DAGGER, "")
    s = SUP_PAREN_RE.sub("", s)
    s = CIRCLED_ALPHA_RE.sub("", s)
    s = STRAY_LATIN_NOTE_RE.sub("", s)
    return MULTI_SPACE_RE.sub(" ", s).strip()


def parse_editorial_text(raw_txt: str, row_type: str) -> ParsedEditorialText:
    """Parse raw Tamil Bible dump text into clean display text, search text, and metadata."""
    nfc_raw = normalize_nfc(raw_txt)
    if nfc_raw.strip().lower() == "same as above":
        return ParsedEditorialText(
            clean_txt="",
            search_txt="",
            is_placeholder=True,
        )

    has_para = PARAGRAPH_END in nfc_raw
    has_poetry = (PARA_MARK in nfc_raw) or ("\u207d" in nfc_raw)
    has_heading_sep = HEADING_SEP in nfc_raw

    # Extract merged verse range (e.g., ❮4-5❯)
    merged_match = MERGED_RANGE_RE.search(nfc_raw)
    merged_range = merged_match.group(1).strip() if merged_match else None

    # Extract cross-references (§(...))
    cross_refs: list[str] = []
    for m in CROSS_REF_PAREN_RE.finditer(nfc_raw):
        ref_str = m.group(1).strip()
        if ref_str:
            cross_refs.append(ref_str)
    if not cross_refs and "\u00a7" in nfc_raw:
        for m in CROSS_REF_BARE_RE.finditer(nfc_raw):
            ref_str = _clean_segment(m.group(1))
            if ref_str:
                cross_refs.append(ref_str)

    # Extract footnote markers (*, **, [a], [b], [*], †)
    markers: list[str] = []
    for m in FOOTNOTE_BRACKET_RE.finditer(nfc_raw):
        if m.group(0) not in markers:
            markers.append(m.group(0))
    for m in ASTERISK_RE.finditer(nfc_raw):
        if m.group(0) not in markers:
            markers.append(m.group(0))
    if DAGGER in nfc_raw and DAGGER not in markers:
        markers.append(DAGGER)

    # Extract poetry lines when blank symbol line breaks exist
    poetry_lines: list[str] = []
    if PARA_MARK in nfc_raw:
        for part in nfc_raw.split(PARA_MARK):
            cleaned_line = _clean_segment(part)
            if cleaned_line:
                poetry_lines.append(cleaned_line)

    # Extract heading parts when heading separator exists
    heading_parts: list[str] = []
    if row_type == "T" and HEADING_SEP in nfc_raw:
        for part in nfc_raw.split(HEADING_SEP):
            cleaned_part = _clean_segment(part)
            if cleaned_part:
                heading_parts.append(cleaned_part)

    # Build clean human-readable text
    if row_type == "T" and heading_parts:
        clean_txt = " — ".join(heading_parts)
    elif poetry_lines:
        clean_txt = " ".join(poetry_lines)
    else:
        clean_txt = _clean_segment(nfc_raw.replace(PARA_MARK, " ").replace(HEADING_SEP, " — "))

    # Build search text (never empty if clean_txt has content)
    search_txt = normalize_for_search(clean_txt)

    return ParsedEditorialText(
        clean_txt=clean_txt,
        search_txt=search_txt,
        has_paragraph_break=has_para,
        has_poetry=has_poetry,
        poetry_lines=poetry_lines,
        has_heading_separator=has_heading_sep,
        heading_parts=heading_parts,
        merged_range=merged_range,
        footnote_markers=markers,
        cross_refs=cross_refs,
        is_placeholder=False,
    )


def count_tamil_syllable_bases(word: str) -> int:
    """Count approximate Tamil base characters (consonants + independent vowels)."""
    return sum(
        1 for ch in word if (0x0B85 <= ord(ch) <= 0x0B94) or (0x0B95 <= ord(ch) <= 0x0BB9)
    )


def _strip_sandhi(word: str) -> str:
    """Remove trailing doubled hard-consonant sandhi marker (க்/ச்/த்/ப்) if safe."""
    for end in _SANDHI_ENDINGS:
        if word.endswith(end) and len(word) - len(end) >= 3:
            # Avoid stripping genuine word roots ending in a single consonant + pulli
            base = word[: -len(end)]
            if count_tamil_syllable_bases(base) >= 2 and base[-1] in TAMIL_VOWEL_SIGNS:
                return base
    return word


def stem_tamil_word(word: str) -> str:
    """Generate a conservative morphological stem for Tamil search recall.

    Handles common case/plural/clitic endings and restores pulli when stripping
    vowel-sign-initial suffixes (e.g., 'கடவுளின்' -> 'கடவுள்', 'இயேசுவை' -> 'இயேசு').
    """
    w = normalize_nfc(word).strip()
    w = ZERO_WIDTH_RE.sub("", w)
    if not w or not TAMIL_WORD_RE.fullmatch(w):
        return w.lower()

    w = _strip_sandhi(w)

    # Known safe restoration endings after vowel-sign stripping
    for suffix, repl in _SUFFIX_RULES:
        if w.endswith(suffix):
            candidate = w[: -len(suffix)] + repl
            if count_tamil_syllable_bases(candidate) < 2 or len(candidate) < 3:
                continue
            # If suffix starts with a Tamil vowel sign (e.g. 'ின்', 'ில்', 'ால்', 'ோடு'),
            # the preceding character is a bare consonant that needs a pulli:
            # கடவுள + ் -> கடவுள்
            if (
                suffix[0] in TAMIL_VOWEL_SIGNS
                and candidate
                and candidate[-1] in TAMIL_CONSONANTS
            ):
                return candidate + PULLI
            # Special common Tamil stem repairs for -உ / -வ் / -த் glide insertion
            if suffix in ("வின்", "வுக்கு", "வுடன்", "வோடு", "வால்", "வில்", "விடம்", "வை"):
                # இயேசுவின் -> இயேசு
                return candidate
            if suffix in (
                "த்தின்",
                "த்திற்கு",
                "த்தால்",
                "த்தில்",
                "த்தோடு",
                "த்துடன்",
                "த்தை",
                "த்து",
            ):
                # உலகத்தின் -> உலக (matches உலகம் / உலகை / உலகின் via prefix/trigram)
                return candidate
            return candidate
    return w


def extract_search_tokens(query: str) -> list[str]:
    """Tokenize a normalized query string preserving Tamil & Latin/digit tokens."""
    norm = normalize_for_search(query)
    if not norm:
        return []
    return [tok for tok in norm.split() if tok]


def expand_stem_terms(query: str) -> list[str]:
    """Return deduplicated morphological prefix/stem terms for a Tamil query."""
    tokens = extract_search_tokens(query)
    stems: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        stem = stem_tamil_word(tok)
        # Build a safe prefix core for FTS5 prefix matching:
        # e.g., 'கடவுள்' -> also allow 'கடவுள' so it matches 'கடவுளின்', 'கடவுளாகிய'
        variants = [tok, stem]
        if stem.endswith(PULLI) and len(stem) >= 4:
            variants.append(stem[:-1])
        # If Tamil word ends in உ (e.g., அன்பு, இயேசு) also try without trailing உ for inflections
        if tok.endswith("\u0bc1") and count_tamil_syllable_bases(tok) >= 2 and len(tok) >= 4:
            variants.append(tok[:-1])
        # If Tamil word ends in ம் (e.g., உலகம், பாவம்) also try stem without ம் for -த்த/-த்தின்
        if tok.endswith("\u0bae\u0bcd") and count_tamil_syllable_bases(tok) >= 3:
            variants.append(tok[:-2])
        for v in variants:
            if v and v not in seen and len(v) >= 2:
                seen.add(v)
                stems.append(v)
    return stems


def escape_fts5_term(term: str) -> str:
    """Safely quote a single token for FTS5 MATCH syntax."""
    escaped = term.replace('"', '""')
    return f'"{escaped}"'
