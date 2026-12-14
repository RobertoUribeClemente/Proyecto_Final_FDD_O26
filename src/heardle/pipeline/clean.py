"""Title cleaning and alias generation for Apple track names."""

from __future__ import annotations

import re

from heardle.text import normalize, strip_answer_annotation

_MATCHING_CLOSE = {"(": ")", "[": "]"}

_FEAT_RE = re.compile(r"^(?:feat|ft)(?:\.|\b)", re.IGNORECASE)
_WITH_RE = re.compile(r"^with\b", re.IGNORECASE)
_REMASTER_RE = re.compile(r"\bremaster(?:ed)?\b", re.IGNORECASE)
_SPANISH_REMASTER_RE = re.compile(
    r"(?:\d{4}\s+)?(?:versi[oó]n\s+)?remasterizad[oa](?:\s+\d{4})?",
    re.IGNORECASE,
)
_LIVE_RE = re.compile(
    r"live(?:\s+(?:at|from|in|on|version|recording)\b.*)?"
    r"|en\s+vivo(?:\s+(?:en|desde)\s+.+)?",
    re.IGNORECASE,
)
_SINGLE_RE = re.compile(r"^single$", re.IGNORECASE)

_SLASH_RE = re.compile(r"\s+/\s+")
_SPACED_DASH_RE = re.compile(r"\s+-\s+")
_SPACES_RE = re.compile(r"\s+")

_GENERIC_QUALIFIER_RE = re.compile(
    r"(?:part|pt|vol|volume|chapter|ch|act)\s+(?:\d+|[ivxlcdm]+)"
    r"|intro|outro|interlude|reprise|skit"
)
_ALIAS_VERSION_RE = re.compile(
    r"^version\b|\b(?:remix|edit|version|mix|demo|instrumental|acoustic)$"
)


def _matched_delimiters(text: str) -> dict[int, int]:
    """Return a map of open_idx -> close_idx for balanced () and [] pairs."""
    stack: list[tuple[int, str]] = []
    pairs: dict[int, int] = {}
    for idx, ch in enumerate(text):
        if ch in _MATCHING_CLOSE:
            stack.append((idx, ch))
        elif stack and _MATCHING_CLOSE[stack[-1][1]] == ch:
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


def _split_top_level(
    text: str, separator: re.Pattern[str], *, last_only: bool = False
) -> list[str]:
    """Split on separators outside balanced parentheses and brackets."""
    spans = _top_level_spans(_matched_delimiters(text))
    matches = [
        match
        for match in separator.finditer(text)
        if not any(start <= match.start() <= end for start, end in spans)
    ]
    parts: list[str] = []
    last = 0
    for match in matches[-1:] if last_only else matches:
        parts.append(text[last : match.start()])
        last = match.end()
    parts.append(text[last:])
    return parts


def _is_credit_annotation(inner: str, *, allow_with: bool) -> bool:
    stripped = inner.strip()
    return bool(_FEAT_RE.match(stripped) or (allow_with and _WITH_RE.match(stripped)))


def _is_version_annotation(inner: str) -> bool:
    stripped = inner.strip()
    return bool(
        _REMASTER_RE.search(stripped)
        or _SPANISH_REMASTER_RE.fullmatch(stripped)
        or _LIVE_RE.fullmatch(stripped)
    )


def _is_dash_metadata(segment: str) -> bool:
    return bool(_SINGLE_RE.match(segment.strip()) or _is_version_annotation(segment))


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

    sub_items = [item for part in _split_top_level(inner, _SLASH_RE) if (item := part.strip())]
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
    end_index = len(text) - 1
    return next(
        (start for start, end in _top_level_spans(_matched_delimiters(text)) if end == end_index),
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
        dash_split = _split_top_level(work, _SPACED_DASH_RE, last_only=True)
        if len(dash_split) == 2:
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
    parts = _split_top_level(track_name.strip(), _SLASH_RE)
    return " / ".join(cleaned for part in parts if (cleaned := _clean_single_segment(part)))


def _without_version_suffix(part: str) -> str:
    """Shorten a title with a trailing parenthetical version label."""
    while (start := _trailing_open_index(part)) is not None:
        if part[start] != "(" or not _ALIAS_VERSION_RE.search(normalize(part[start + 1 : -1])):
            break
        part = part[:start].rstrip()
    return part


def aliases(track_name: str) -> list[str]:
    """Build deterministic, unique, nonempty normalized aliases from a track name."""
    cleaned = clean_title(track_name)
    cleaned_alias = _normalize_alias(cleaned)
    if not cleaned_alias:
        return []

    result = dict.fromkeys((cleaned_alias, _normalize_alias(track_name)))
    for part in _split_top_level(cleaned, _SLASH_RE):
        segments = _split_top_level(part, _SPACED_DASH_RE)
        # Keep structural subtitles such as "Part 2" attached to their title.
        if _GENERIC_QUALIFIER_RE.fullmatch(_normalize_alias(segments[-1])):
            segments = []
        for segment in [part, *segments]:
            for candidate in (segment, _without_version_suffix(segment), strip_answer_annotation(segment)):
                norm = _normalize_alias(candidate)
                lead = normalize(_strip_trailing_balanced_groups(candidate)) or norm
                if norm and not (
                    _GENERIC_QUALIFIER_RE.fullmatch(norm)
                    or _ALIAS_VERSION_RE.search(lead)
                    or _is_dash_metadata(lead)
                    or _FEAT_RE.match(lead)
                ):
                    result[norm] = None

    return list(result)
