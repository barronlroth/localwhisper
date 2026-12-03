"""Wispr Flow–style deterministic transcript cleanup, personal dictionary, and context spacing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class DictionaryEntry:
    spoken: str
    replacement: str
    case_sensitive: bool = False


# Hesitation fillers that should be stripped in non-raw modes.
_FILLER_WORDS = r"(?:um+|uh+|uhm+|erm+|hmm+|mm-?hmm)"

# Leading filler at start of sentence: "Um, let's go" -> "Let's go"
_LEADING_FILLER_RE = re.compile(
    rf"(^|[.!?]\s+|\n){_FILLER_WORDS}(?:[,\s]+|$)",
    flags=re.IGNORECASE,
)

# Mid-sentence filler: "I was, uh, thinking" -> "I was thinking"
_MID_FILLER_RE = re.compile(
    rf"(?:,\s*)?\b{_FILLER_WORDS}\b(?:,\s*|\s+)",
    flags=re.IGNORECASE,
)

# Immediate single-word stutter: "I I think" -> "I think"
_STUTTER_RE = re.compile(r"\b([A-Za-z']+)\s+\1\b", flags=re.IGNORECASE)
_ALLOWED_DOUBLES = {"had", "that", "is", "was", "do", "can", "will", "very", "really", "so"}

# Spoken line/paragraph breaks
_NEW_PARAGRAPH_RE = re.compile(r"\s*[,.]?\s*\bnew paragraph\b[.,]?\s*", flags=re.IGNORECASE)
_NEW_LINE_RE = re.compile(r"\s*[,.]?\s*\bnew line\b[.,]?\s*", flags=re.IGNORECASE)

# Spoken punctuation (absorbs stray surrounding punctuation/spaces from ASR)
_EXCLAMATION_RE = re.compile(
    r"[ \t]*[.,;:]?[ \t]*\bexclamation\s+(?:point|mark)\b[.,;:]?",
    flags=re.IGNORECASE,
)
_QUESTION_RE = re.compile(
    r"[ \t]*[.,;:]?[ \t]*\bquestion\s+mark\b[.,;:]?",
    flags=re.IGNORECASE,
)

# Always-on spoken bullet cues (safe against everyday phrases like "dodged a bullet" / "bullet train")
_EXPLICIT_BULLET_RE = re.compile(
    r"(?:[ \t]*[.,;:]?[ \t]*)\b(?:(?:next|new)\s+bullet(?:\s+point)?|bullet\s+point)\b[ \t]*[:,.-]?[ \t]*",
    flags=re.IGNORECASE,
)
_START_BULLET_RE = re.compile(
    r"(^|\n|[.!?][ \t]+)bullet\b(?!\s+(?:train|proof|hole|holes|points|journal|belt|wound|wounds|time))\s*[:,.-]?[ \t]*(?=\S)",
    flags=re.IGNORECASE,
)

# Punctuation & spacing cleanup
_SPACE_BEFORE_PUNCT_RE = re.compile(r"[ \t]+([,.;:!?])")
_DUP_COMMA_RE = re.compile(r",\s*,+")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_SENTENCE_START_RE = re.compile(r"(^|[.!?]\s+|\n|-\s+)([a-z])")

_KEEP_CAPS_FIRST = {"I", "I'm", "I've", "I'll", "I'd"}


def _apply_dictionary(text: str, entries: Iterable[DictionaryEntry]) -> tuple[str, set[str]]:
    """Apply personal dictionary replacements longest-phrase-first.

    Returns (updated_text, protected_leading_words) so context-lowercasing won't undo
    explicitly cased dictionary replacements like "Tailscale" or "Parakeet".
    """
    sorted_entries = sorted(
        (e for e in entries if e.spoken.strip()),
        key=lambda e: len(e.spoken.strip()),
        reverse=True,
    )
    protected: set[str] = set()
    result = text

    for entry in sorted_entries:
        spoken = entry.spoken.strip()
        replacement = entry.replacement
        flags = 0 if entry.case_sensitive else re.IGNORECASE

        prefix = r"\b" if re.match(r"^\w", spoken) else ""
        suffix = r"\b" if re.search(r"\w$", spoken) else ""
        pattern = re.compile(f"{prefix}{re.escape(spoken)}{suffix}", flags=flags)

        if pattern.search(result):
            result = pattern.sub(lambda _: replacement, result)
            first_token = replacement.strip().split(" ", 1)[0]
            if first_token and any(c.isupper() for c in first_token):
                protected.add(first_token)

    return result, protected


def _apply_spoken_punctuation(text: str) -> str:
    out = _EXCLAMATION_RE.sub("!", text)
    out = _QUESTION_RE.sub("?", out)
    # Collapse accidental duplicates like "!!" -> "!" if ASR already emitted one
    out = re.sub(r"!\s*!", "!", out)
    out = re.sub(r"\?\s*\?", "?", out)
    # Ensure a space after ! or ? when followed directly by a word
    out = re.sub(r"([!?])([A-Za-z0-9])", r"\1 \2", out)
    return out


def _remove_fillers(text: str) -> str:
    out = text
    for _ in range(4):
        nxt = _LEADING_FILLER_RE.sub(r"\1", out)
        if nxt == out:
            break
        out = nxt
    out = _MID_FILLER_RE.sub(" ", out)
    out = _DUP_COMMA_RE.sub(",", out)
    out = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", out)
    out = _MULTI_SPACE_RE.sub(" ", out).strip()
    out = re.sub(r"^[,;:\s]+", "", out)
    return out


def _collapse_stutters(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        word = match.group(1)
        if word.lower() in _ALLOWED_DOUBLES:
            return match.group(0)
        return word

    return _STUTTER_RE.sub(_replace, text)


def _format_bullets(text: str) -> str:
    """Convert unambiguous spoken bullet cues ('bullet point', 'next bullet', or
    sentence-initial 'bullet ...') into clean '- ' markdown lines without touching
    normal phrases like 'dodged a bullet' or 'bullet train'.
    """
    out = _EXPLICIT_BULLET_RE.sub("\n- ", text)
    out = _START_BULLET_RE.sub(
        lambda m: ("\n- " if m.group(1).strip() else f"{m.group(1)}- "),
        out,
    )
    if "\n- " in out or out.startswith("- "):
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        out = "\n".join(lines)
    return out


def _strip_trailing_period(text: str) -> str:
    """Drop a single trailing period at the end of a message, keeping '...', '?', '!'."""
    if text.endswith(".") and not text.endswith(".."):
        return text[:-1]
    return text


def _apply_context_awareness(
    text: str,
    context_before: str | None,
    protected_words: set[str],
    smart_spacing: bool = True,
    preserve_lowercase: bool = False,
) -> str:
    if not text or not context_before:
        return text

    ctx = context_before
    trimmed_ctx = ctx.rstrip(" \t")

    if trimmed_ctx:
        last_non_space = trimmed_ctx[-1]
        is_mid_sentence = last_non_space not in ".!?\n\r([{—–"
    else:
        is_mid_sentence = False

    out = text

    if is_mid_sentence and out and not preserve_lowercase and not out.startswith("- "):
        m = re.match(r"^([A-Za-z']+)(.*)", out, flags=re.DOTALL)
        if m:
            first_word, rest = m.group(1), m.group(2)
            is_acronym = len(first_word) >= 2 and first_word.isupper()
            is_camel_brand = any(c.isupper() for c in first_word[1:])
            if (
                first_word not in _KEEP_CAPS_FIRST
                and first_word not in protected_words
                and not is_acronym
                and not is_camel_brand
                and first_word[0].isupper()
            ):
                out = first_word[0].lower() + first_word[1:] + rest

    if smart_spacing and ctx and not ctx[-1].isspace() and ctx[-1] not in "([{\"'\u201c\u2018/":
        if not out[0].isspace() and out[0] not in ".,!?;:)]}\"'":
            out = " " + out

    return out


def clean_transcript(
    raw_text: str,
    *,
    mode: str = "formal",
    dictionary: Iterable[DictionaryEntry] | None = None,
    context_before: str | None = None,
    smart_spacing: bool = True,
) -> str:
    """Clean and format a raw Parakeet transcription for direct insertion into iOS text fields.

    Supported modes:
    - ``formal`` (alias ``clean``, ``notes``): full punctuation & capitalization, filler/stutter
      cleanup, spoken punctuation & bullets, personal dictionary.
    - ``casual``: natural capitalization & commas, drops trailing period.
    - ``very_casual``: all lowercase (keeps natural commas), drops trailing period.
    - ``raw``: verbatim Parakeet output (plus dictionary & optional smart spacing).
    """
    text = (raw_text or "").strip()
    if not text:
        return ""

    normalized_mode = (mode or "formal").lower().strip().replace(" ", "_").replace("-", "_")
    if normalized_mode in {"clean", "notes"}:
        normalized_mode = "formal"

    protected_words: set[str] = set()
    dict_list = list(dictionary) if dictionary else []

    if normalized_mode != "raw":
        text = _NEW_PARAGRAPH_RE.sub("\n\n", text)
        text = _NEW_LINE_RE.sub("\n", text)
        text = _apply_spoken_punctuation(text)
        text = _remove_fillers(text)
        text = _collapse_stutters(text)
        text = _format_bullets(text)
        # Re-capitalize sentence & bullet starts after cleanup
        text = _SENTENCE_START_RE.sub(lambda m: m.group(1) + m.group(2).upper(), text)

    if normalized_mode == "very_casual":
        ci_entries = [e for e in dict_list if not e.case_sensitive]
        cs_entries = [e for e in dict_list if e.case_sensitive]
        if ci_entries:
            text, _ = _apply_dictionary(text, ci_entries)
        text = text.lower()
        if cs_entries:
            text, protected_words = _apply_dictionary(text, cs_entries)
        text = _strip_trailing_period(text)
    else:
        if dict_list:
            text, protected_words = _apply_dictionary(text, dict_list)
        if normalized_mode == "casual":
            text = _strip_trailing_period(text)

    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _MULTI_SPACE_RE.sub(" ", text)
    text = "\n".join(line.strip() for line in text.splitlines()).strip()

    if normalized_mode != "raw" or smart_spacing:
        text = _apply_context_awareness(
            text,
            context_before=context_before,
            protected_words=protected_words,
            smart_spacing=smart_spacing,
            preserve_lowercase=(normalized_mode == "very_casual"),
        )

    return text
