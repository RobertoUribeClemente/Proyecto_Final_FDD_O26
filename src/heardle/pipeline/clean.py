"""Title cleaning and alias generation for Apple track names."""

from __future__ import annotations

import re

from heardle.text import normalize

_MATCHING_CLOSE = {"(": ")", "[": "]"}
_CLOSING_DELIMS = {")", "]"}

_FEAT_RE = re.compile(r"^(?:feat|ft)(?:\.|\b)", re.IGNORECASE)
_WITH_RE = re.compile(r"^with\b", re.IGNORECASE)
_REMASTER_RE = re.compile(r"\bremaster(?:ed)?\b", re.IGNORECASE)
_LIVE_RE = re.compile(
    r"^live(?:\s+(?:at|from|in|on|version|recording)\b.*)?$",
    re.IGNORECASE,
)
_SINGLE_RE = re.compile(r"^single$", re.IGNORECASE)

_TOP_LEVEL_SLASH_RE = re.compile(r"\s+/\s+")
_SPACED_DASH_RE = re.compile(r"\s+-\s+")
_SPACES_RE = re.compile(r"\s+")

_GENERIC_QUALIFIER_RE = re.compile(
    r"^(?:"
    r"(?:part|pt|vol|volume|chapter|ch|act)\s+(?:\d+|[ivxlcdm]+)"
    r"|intro|outro|interlude|reprise|skit|instrumental|acoustic"
    r"|remix|edit|version|mix|demo|live|single|remaster(?:ed)?"
    r")$",
    re.IGNORECASE,
)


def _matched_delimiters(text: str) -> dict[int, int]:
    """Return a map of open_idx -> close_idx for balanced () and [] pairs."""
    stack: list[tuple[int, str]] = []
    pairs: dict[int, int] = {}
    for idx, ch in enumerate(text):
        if ch in _MATCHING_CLOSE:
            stack.append((idx, ch))
        elif ch in _CLOSING_DELIMS:
            if stack and _MATCHING_CLOSE[stack[-1][1]] == ch:
                open_idx, _ = stack.pop()
                pairs[open_idx] = idx
    return pairs


def _top_level_spans(pairs: dict[int, int]) -> list[tuple[int, int]]:
    """Return sorted, non-overlapping top-level (open_idx, close_idx) spans."""
    spans: list[tuple[int, int]] = []
    cursor = -1
    for open_idx in sorted(pairs):
        if open_idx <= cursor:
            continue
        close_idx = pairs[open_idx]
        spans.append((open_idx, close_idx))
        cursor = close_idx
    return spans


def _inside_spans(index: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= index <= end for start, end in spans)


def _split_top_level_slashes(text: str) -> list[str]:
    """Split text on spaced slashes outside balanced parentheses and brackets."""
    spans = _top_level_spans(_matched_delimiters(text))
    parts: list[str] = []
    last = 0
    for match in _TOP_LEVEL_SLASH_RE.finditer(text):
        if _inside_spans(match.start(), spans):
            continue
        parts.append(text[last : match.start()].strip())
        last = match.end()
    parts.append(text[last:].strip())
    return [part for part in parts if part]


def _last_top_level_dash(text: str) -> tuple[str, str] | None:
    """Split text at the rightmost spaced dash outside balanced delimiters."""
    spans = _top_level_spans(_matched_delimiters(text))
    last_match: re.Match[str] | None = None
    for match in _SPACED_DASH_RE.finditer(text):
        if not _inside_spans(match.start(), spans):
            last_match = match
    if last_match is None:
        return None
    return text[: last_match.start()], text[last_match.end() :]


def _is_credit_annotation(inner: str, *, allow_with: bool) -> bool:
    stripped = inner.strip()
    if _FEAT_RE.match(stripped):
        return True
    return allow_with and bool(_WITH_RE.match(stripped))


def _is_version_annotation(inner: str) -> bool:
    stripped = inner.strip()
    return bool(_REMASTER_RE.search(stripped) or _LIVE_RE.match(stripped))


def _is_dash_metadata(segment: str) -> bool:
    stripped = segment.strip()
    return bool(
        _SINGLE_RE.match(stripped)
        or _LIVE_RE.match(stripped)
        or _REMASTER_RE.search(stripped)
    )


def _clean_annotation_group(
    open_char: str,
    inner: str,
    close_char: str,
    *,
    allow_with: bool,
) -> str | None:
    """Return a cleaned annotation group, or None if the entire group is metadata."""
    if _is_credit_annotation(inner, allow_with=allow_with):
        return None

    sub_items = _split_top_level_slashes(inner)
    if len(sub_items) > 1:
        kept = [
            item
            for item in sub_items
            if not (
                _is_credit_annotation(item, allow_with=allow_with)
                or _is_version_annotation(item)
            )
        ]
        if not kept:
            return None
        return f"{open_char}{' / '.join(kept)}{close_char}"

    if _is_version_annotation(inner):
        return None

    return f"{open_char}{inner.strip()}{close_char}"


def _strip_top_level_feat_groups(text: str) -> str:
    """Remove balanced feat./ft. groups anywhere at top level."""
    spans = _top_level_spans(_matched_delimiters(text))
    if not spans:
        return text

    chunks: list[str] = []
    cursor = 0
    for open_idx, close_idx in spans:
        inner = text[open_idx + 1 : close_idx]
        if _is_credit_annotation(inner, allow_with=False):
            chunks.append(text[cursor:open_idx])
            cursor = close_idx + 1
    chunks.append(text[cursor:])
    return _SPACES_RE.sub(" ", "".join(chunks)).strip()


def _trailing_open_index(text: str) -> int | None:
    """Return the opening index if text ends with a balanced () or [] group."""
    if not text:
        return None
    end_idx = len(text) - 1
    top_spans = _top_level_spans(_matched_delimiters(text))
    return next(
        (open_idx for open_idx, close_idx in top_spans if close_idx == end_idx),
        None,
    )


def _strip_trailing_balanced_groups(text: str) -> str:
    """Remove trailing balanced () and [] groups to expose a dash segment's lead label."""
    work = text.strip()
    while (trailing_open := _trailing_open_index(work)) is not None:
        work = work[:trailing_open].rstrip()
    return work


def _clean_single_segment(segment: str) -> str:
    """Clean one medley segment by removing metadata one trailing segment at a time."""
    work = _strip_top_level_feat_groups(segment.strip())
    kept_trailing_groups: list[str] = []

    while work:
        dash_split = _last_top_level_dash(work)
        if dash_split is not None:
            before, after = dash_split
            lead = _strip_trailing_balanced_groups(after)
            if lead and _is_dash_metadata(lead):
                work = before.rstrip()
                continue

        trailing_open = _trailing_open_index(work)
        if trailing_open is not None:
            end_idx = len(work) - 1
            open_char = work[trailing_open]
            close_char = work[end_idx]
            inner = work[trailing_open + 1 : end_idx]
            prefix = work[:trailing_open].rstrip()
            cleaned_group = _clean_annotation_group(
                open_char,
                inner,
                close_char,
                allow_with=bool(prefix),
            )
            if cleaned_group is not None:
                kept_trailing_groups.append(cleaned_group)
            work = prefix
            continue

        break

    parts: list[str] = [work] if work else []
    parts.extend(reversed(kept_trailing_groups))
    return _SPACES_RE.sub(" ", " ".join(parts)).strip()


def _normalize_alias(text: str) -> str:
    """Apply shared normalize() to a fixed point for Unicode-consistent deduplication."""
    previous = normalize(text)
    while True:
        current = normalize(previous)
        if current == previous:
            return current
        previous = current


def clean_title(track_name: str) -> str:
    """Strip promotional and version metadata while preserving meaningful title parts.

    Returns an empty string if the track name consists solely of removable metadata.
    """
    original = track_name.strip()
    if not original:
        return ""

    medley_parts = _split_top_level_slashes(original)
    cleaned_parts = [_clean_single_segment(part) for part in medley_parts]
    nonempty_parts = [part for part in cleaned_parts if part]
    return " / ".join(nonempty_parts)


def aliases(track_name: str) -> list[str]:
    """Build deterministic, unique, nonempty normalized aliases from a track name."""
    cleaned = clean_title(track_name)
    if not cleaned or not _normalize_alias(cleaned):
        return []

    candidates: list[str] = [cleaned, track_name]

    medley_parts = _split_top_level_slashes(cleaned)
    if len(medley_parts) > 1:
        for part in medley_parts:
            norm_part = _normalize_alias(part)
            if norm_part and not _GENERIC_QUALIFIER_RE.match(norm_part):
                candidates.append(part)

    result: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        norm = _normalize_alias(candidate)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)

    return result
