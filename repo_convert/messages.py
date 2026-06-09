from __future__ import annotations

import re

from repo_convert.patch import apply_replacements


_DOC_SUBJECT_RE = re.compile(
    r"^(?:docs?\s*[\(:]|documentation\s*:)",
    re.IGNORECASE,
)

_RENAME_SUBJECT_RE = re.compile(r"\brename(?:d|s|ing)?\b", re.IGNORECASE)

_DOC_PHRASE_RES = (
    re.compile(r"\breadme(?:_\w+)?(?:\.md)?\b", re.IGNORECASE),
    re.compile(r"\bchangelog\b", re.IGNORECASE),
    re.compile(r"\b(?:\.md|markdown)\b", re.IGNORECASE),
    re.compile(r"\blicense(?:s|\.(?:txt|md))?\b", re.IGNORECASE),
    re.compile(r"\b(?:\.github|github/workflows)\b", re.IGNORECASE),
    re.compile(r"\bexamples?/\b", re.IGNORECASE),
    re.compile(r"\bdocumentation\b", re.IGNORECASE),
    re.compile(r"\btable of contents\b|\btoc\b", re.IGNORECASE),
    re.compile(r"\bblog post\b", re.IGNORECASE),
    re.compile(r"\bwechat[-\w]*(?:qrcode|group)\b", re.IGNORECASE),
    re.compile(r"\bicon in readme\b", re.IGNORECASE),
    re.compile(r"\bupdate readme\b", re.IGNORECASE),
    re.compile(r"\badd readme\b", re.IGNORECASE),
)


def _excluded_topics(exclude_globs: list[str]) -> set[str]:
    topics: set[str] = set()
    normalized = {pattern.lower() for pattern in exclude_globs}
    if any("*.md" in pattern or pattern.endswith(".md") for pattern in normalized):
        topics.update({"readme", "markdown", "md"})
    if any("license" in pattern for pattern in normalized):
        topics.add("license")
    if any("example" in pattern for pattern in normalized):
        topics.add("examples")
    if any("changelog" in pattern for pattern in normalized):
        topics.add("changelog")
    if any(".github" in pattern for pattern in normalized):
        topics.add("github_meta")
    if any("image" in pattern for pattern in normalized):
        topics.add("images")
    return topics


def _matches_excluded_topic(message: str, topics: set[str]) -> bool:
    lowered = message.lower()
    if "readme" in topics and re.search(r"\breadme", lowered):
        return True
    if "markdown" in topics and re.search(r"\b(?:\.md|markdown)\b", lowered):
        return True
    if "md" in topics and re.search(r"\.md\b", lowered):
        return True
    if "license" in topics and re.search(r"\blicense", lowered):
        return True
    if "examples" in topics and re.search(r"\bexamples?\b", lowered):
        return True
    if "changelog" in topics and re.search(r"\bchangelog\b", lowered):
        return True
    if "github_meta" in topics and re.search(r"\b\.github\b", lowered):
        return True
    if "images" in topics and re.search(r"\b(?:images/|qrcode|qr code|wechat)\b", lowered):
        return True
    return False


def _has_code_change_hint(message: str) -> bool:
    if re.match(
        r"^(?:feat|fix|refactor|chore|style|test|perf|build|ci|revert|bugfix|feature|"
        r"tweak|major|breaking)\b",
        message,
        flags=re.IGNORECASE,
    ):
        return True
    if re.search(
        r"\b(?:fix(?:ed|es)?|add(?:ed|s)?|remove(?:d|s)?|support|implement|refactor|"
        r"optimiz(?:e|es|ed|ing)|bugfix|breaking)\b",
        message,
        flags=re.IGNORECASE,
    ):
        return True
    return len(message.strip()) >= 24


def is_rename_subject(message: str) -> bool:
    return bool(_RENAME_SUBJECT_RE.search(message.strip()))


def should_drop_subject(
    original: str,
    sanitized: str,
    exclude_globs: list[str],
) -> bool:
    if not sanitized.strip():
        return True
    if is_rename_subject(original) or is_rename_subject(sanitized):
        return True
    if is_doc_only_subject(original, exclude_globs):
        return True

    topics = _excluded_topics(exclude_globs)
    if _matches_excluded_topic(original, topics) and not _has_code_change_hint(sanitized):
        return True

    if is_doc_only_subject(sanitized, exclude_globs):
        return True

    return False


def is_doc_only_subject(message: str, exclude_globs: list[str]) -> bool:
    stripped = message.strip()
    if not stripped:
        return True

    topics = _excluded_topics(exclude_globs)
    if _DOC_SUBJECT_RE.match(stripped):
        return True

    if not _matches_excluded_topic(stripped, topics):
        return False

    code_hint = re.search(
        r"\b(?:feat|fix|refactor|perf|test|build|ci|bugfix|feature|major|breaking)\b"
        r"(?!.*\b(?:readme|\.md|markdown|documentation|changelog|license)\b)",
        stripped,
        flags=re.IGNORECASE,
    )
    if code_hint:
        return False

    return True


def strip_doc_references(message: str, exclude_globs: list[str]) -> str:
    text = message.strip()
    if not text:
        return ""

    topics = _excluded_topics(exclude_globs)
    if not topics:
        return text

    text = re.sub(r"^docs?\([^)]*\)\s*:\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^docs?\s*:\s*", "", text, flags=re.IGNORECASE)

    if "readme" in topics:
        text = re.sub(r"\(?#?\d+\)?\s*$", "", text).strip()
        text = re.sub(
            r"\s*(?:in|to|for|from)\s+readme(?:_\w+)?(?:\.md)?(?:\s+and\s+readme(?:_\w+)?(?:\.md)?)?",
            "",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(r"\breadme(?:_\w+)?(?:\.md)?\b", "", text, flags=re.IGNORECASE)

    for pattern in _DOC_PHRASE_RES:
        if _phrase_applies(pattern, topics):
            text = pattern.sub("", text)

    text = re.sub(r"\s{2,}", " ", text)
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r":\s*,", ":", text)
    text = re.sub(r"\s+,", ",", text)
    text = text.strip(" ,:-")

    if _matches_excluded_topic(text, topics):
        return ""

    if is_doc_only_subject(text, exclude_globs):
        return ""

    return text


def _phrase_applies(pattern: re.Pattern[str], topics: set[str]) -> bool:
    sample = pattern.pattern.lower()
    if "readme" in sample and "readme" not in topics:
        return False
    if "changelog" in sample and "changelog" not in topics:
        return False
    if r"\.md" in sample and "markdown" not in topics and "md" not in topics:
        return False
    if "license" in sample and "license" not in topics:
        return False
    if "github" in sample and "github_meta" not in topics:
        return False
    if "example" in sample and "examples" not in topics:
        return False
    return True


def prepare_commit_message(
    subjects: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
) -> str:
    cleaned_parts: list[str] = []
    seen: set[str] = set()

    for subject in subjects:
        replaced = apply_replacements(subject, replacements)
        sanitized = strip_doc_references(replaced, exclude_globs)
        if should_drop_subject(replaced, sanitized, exclude_globs):
            continue
        key = sanitized.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned_parts.append(sanitized)

    if len(cleaned_parts) == 1:
        return cleaned_parts[0]

    if cleaned_parts:
        return "\n\n".join(cleaned_parts)

    return _fallback_commit_message(subjects, replacements, exclude_globs)


def _fallback_commit_message(
    subjects: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
) -> str:
    for subject in subjects:
        replaced = apply_replacements(subject, replacements)
        if is_rename_subject(replaced):
            continue
        generic = re.sub(
            r"(?i)\b(?:readme|\.md|markdown|documentation|changelog|license|examples?)\b",
            "",
            replaced,
        )
        generic = re.sub(r"\s{2,}", " ", generic).strip(" ,:-")
        generic = re.sub(r"^docs?\s*:\s*", "chore: ", generic, flags=re.IGNORECASE)
        if generic and not should_drop_subject(replaced, generic, exclude_globs):
            return generic

    return "chore: code maintenance"
