from __future__ import annotations

import re


DIFF_GIT_RE = re.compile(r"^diff --git ", re.MULTILINE)
BINARY_RE = re.compile(r"^GIT binary patch|^Binary files .* differ", re.MULTILINE)


def split_patch_sections(patch: str) -> list[str]:
    if not patch.strip():
        return []

    matches = list(DIFF_GIT_RE.finditer(patch))
    if not matches:
        return [patch] if patch.strip() else []

    sections: list[str] = []
    for index, match in enumerate(matches):
        start = match.start()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(patch)
        sections.append(patch[start:end])
    return sections


def _file_paths(section: str) -> list[str]:
    paths: list[str] = []
    for line in section.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                paths.append(parts[2][2:])
                paths.append(parts[3][2:])
        elif line.startswith("+++ ") and line != "+++ /dev/null":
            paths.append(line[4:])
        elif line.startswith("--- ") and line != "--- /dev/null":
            paths.append(line[4:])
    return paths


def _matches_excluded_path(path: str, exclude_globs: list[str]) -> bool:
    normalized = path.replace("\\", "/").lstrip("./").lower()
    for pattern in exclude_globs:
        glob = pattern.replace("\\", "/").lower()

        if glob.startswith("*."):
            if normalized.endswith(glob[1:]):
                return True
            continue

        if glob.endswith("/**"):
            prefix = glob[:-3].rstrip("/")
            if normalized == prefix or normalized.startswith(prefix + "/"):
                return True
            continue

        if glob.endswith("/"):
            prefix = glob.rstrip("/")
            if normalized == prefix or normalized.startswith(prefix + "/"):
                return True
            continue

        if normalized == glob or normalized.endswith("/" + glob):
            return True

    return False


def section_is_excluded(section: str, exclude_globs: list[str]) -> bool:
    paths = _file_paths(section)
    if not paths:
        return False
    return all(_matches_excluded_path(path, exclude_globs) for path in paths)


def filter_patch(patch: str, exclude_globs: list[str]) -> str:
    kept = [
        section
        for section in split_patch_sections(patch)
        if not section_is_excluded(section, exclude_globs)
    ]
    return "".join(kept)


def apply_replacements(text: str, replacements: list[tuple[str, str]]) -> str:
    result = text
    for old, new in replacements:
        result = result.replace(old, new)
    return result


def transform_patch(
    patch: str,
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
) -> str:
    filtered = filter_patch(patch, exclude_globs)
    if not filtered.strip():
        return ""

    sections: list[str] = []
    for section in split_patch_sections(filtered):
        if BINARY_RE.search(section):
            sections.append(section)
        else:
            sections.append(apply_replacements(section, replacements))
    return "".join(sections)
