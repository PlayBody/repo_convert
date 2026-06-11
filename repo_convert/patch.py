from __future__ import annotations

import re
import subprocess
import tempfile
from pathlib import Path

from repo_convert.comments import strip_comments_from_file
from repo_convert.git import (
    get_commit_patch,
    list_changed_paths,
    read_file_at_commit,
    tree_entry_type,
)


DIFF_GIT_RE = re.compile(r"^diff --git ", re.MULTILINE)
BINARY_RE = re.compile(r"^GIT binary patch|^Binary files .* differ", re.MULTILINE)
GITLINK_SECTION_RE = re.compile(r"^(?:new|deleted) file mode 160000", re.MULTILINE)
SUBPROJECT_LINE_RE = re.compile(r"^[+-]Subproject commit ", re.MULTILINE)
TREE_LISTING_LINE_RE = re.compile(r"^-tree ", re.MULTILINE)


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


def _normalize_excluded_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lower()


def _matches_excluded_path(path: str, exclude_globs: list[str]) -> bool:
    normalized = _normalize_excluded_path(path)
    for pattern in exclude_globs:
        glob = _normalize_excluded_path(pattern)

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


def section_is_gitlink(section: str) -> bool:
    if GITLINK_SECTION_RE.search(section):
        return True
    if SUBPROJECT_LINE_RE.search(section):
        return True
    if TREE_LISTING_LINE_RE.search(section):
        return True
    return False


def _submodule_transition_roots(
    repo: Path,
    commit: str,
    base_commit: str | None,
    changed_paths: list[tuple[str | None, str | None]],
) -> set[str]:
    roots: set[str] = set()
    for old_path, new_path in changed_paths:
        if old_path == ".gitmodules" or new_path == ".gitmodules":
            continue

        path = new_path or old_path
        if not path:
            continue

        base_type = tree_entry_type(repo, base_commit, path) if base_commit else None
        commit_type = tree_entry_type(repo, commit, path)

        if commit_type == "commit" or base_type == "commit":
            roots.add(path)

        if base_type == "tree" and commit_type == "commit":
            roots.add(path)

    return roots


def _skip_changed_path(
    repo: Path,
    commit: str,
    base_commit: str | None,
    old_path: str | None,
    new_path: str | None,
    submodule_roots: set[str],
) -> bool:
    path = new_path or old_path
    if not path:
        return True

    if path == ".gitmodules":
        return True

    for root in submodule_roots:
        if path == root or path.startswith(f"{root}/"):
            return True

    for ref in (base_commit, commit):
        if not ref:
            continue
        entry_type = tree_entry_type(repo, ref, path)
        if entry_type == "commit":
            return True

    if (
        new_path
        and not old_path
        and base_commit
        and tree_entry_type(repo, base_commit, new_path) == "tree"
        and tree_entry_type(repo, commit, new_path) == "commit"
    ):
        return True

    return False


def filter_patch(patch: str, exclude_globs: list[str]) -> str:
    kept = [
        section
        for section in split_patch_sections(patch)
        if not section_is_excluded(section, exclude_globs)
        and not section_is_gitlink(section)
    ]
    return "".join(kept)


def section_is_delete(section: str) -> bool:
    if "deleted file mode" in section:
        return True
    return any(line.strip() == "+++ /dev/null" for line in section.splitlines())


def section_is_new_file(section: str) -> bool:
    if "new file mode" in section:
        return True
    return any(line.strip() == "--- /dev/null" for line in section.splitlines())


def section_source_path(section: str) -> str | None:
    return section_old_path(section)


def section_old_path(section: str) -> str | None:
    for line in section.splitlines():
        if line.startswith("--- ") and line.strip() != "--- /dev/null":
            return line[4:].strip()
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 3:
                return parts[2][2:]
    return None


def section_new_path(section: str) -> str | None:
    for line in section.splitlines():
        if line.startswith("+++ ") and line.strip() != "+++ /dev/null":
            return line[4:].strip()
    return None


def _relative_in_keep_only_dir(path: str, target_dir: str) -> str | None:
    if path == target_dir:
        return ""
    prefix = f"{target_dir}/"
    if path.startswith(prefix):
        return path[len(prefix) :]
    return None


def section_blocked_by_keep_only(
    section: str,
    rules: list[tuple[str, set[str]]],
) -> bool:
    if not rules:
        return False

    for path in _file_paths(section):
        for target_dir, keep_names in rules:
            relative = _relative_in_keep_only_dir(path, target_dir)
            if relative is None:
                continue
            if relative not in keep_names:
                return True
    return False


def _build_keep_only_rules(
    keep_only: dict[str, list[str]] | None,
    replacements: list[tuple[str, str]] | None,
) -> list[tuple[str, set[str]]]:
    if not keep_only or replacements is None:
        return []

    from repo_convert.paths import transform_path

    rules: list[tuple[str, set[str]]] = []
    for source_dir, filenames in keep_only.items():
        target_dir = transform_path(
            source_dir.rstrip("/").replace("\\", "/"),
            replacements,
        )
        rules.append((target_dir, set(filenames)))
    return rules


def filter_patch_for_target(
    patch: str,
    tracked_files: set[str],
    keep_only: dict[str, list[str]] | None = None,
    replacements: list[tuple[str, str]] | None = None,
) -> str:
    if not patch.strip():
        return patch

    rules = _build_keep_only_rules(keep_only, replacements)
    kept: list[str] = []
    for section in split_patch_sections(patch):
        if section_blocked_by_keep_only(section, rules):
            continue

        if section_is_new_file(section):
            new_path = section_new_path(section)
            if new_path and tracked_files and new_path in tracked_files:
                continue
            kept.append(section)
            continue

        old_path = section_old_path(section)
        if old_path and tracked_files and old_path not in tracked_files:
            continue

        kept.append(section)
    return "".join(kept)


def filter_patch_for_tracked_files(patch: str, tracked_files: set[str]) -> str:
    return filter_patch_for_target(patch, tracked_files)


def count_patch_change_lines(patch: str) -> int:
    count = 0
    for line in patch.splitlines():
        if not line:
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+") or line.startswith("-"):
            count += 1
    return count


def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []
    ranges.sort()
    merged = [ranges[0]]
    for start, end in ranges[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _protected_ranges(
    text: str,
    old: str,
    replacements: list[tuple[str, str]],
) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for longer_old, _ in replacements:
        if len(longer_old) <= len(old) or old not in longer_old:
            continue
        start = 0
        while True:
            idx = text.find(longer_old, start)
            if idx == -1:
                break
            ranges.append((idx, idx + len(longer_old)))
            start = idx + 1
    return _merge_ranges(ranges)


def _replace_excluding_longer_containers(
    text: str,
    old: str,
    new: str,
    replacements: list[tuple[str, str]],
) -> str:
    if not old:
        return text
    protected = _protected_ranges(text, old, replacements)
    if not protected:
        return text.replace(old, new)

    parts: list[str] = []
    pos = 0
    while True:
        idx = text.find(old, pos)
        if idx == -1:
            parts.append(text[pos:])
            break
        blocked = any(
            range_start <= idx and idx + len(old) <= range_end
            for range_start, range_end in protected
        )
        parts.append(text[pos:idx])
        parts.append(text[idx : idx + len(old)] if blocked else new)
        pos = idx + len(old)
    return "".join(parts)


def apply_replacements(text: str, replacements: list[tuple[str, str]]) -> str:
    if not replacements:
        return text
    ordered = sorted(replacements, key=lambda pair: len(pair[0]), reverse=True)
    result = text
    for old, new in ordered:
        result = _replace_excluding_longer_containers(result, old, new, ordered)
    return result


def transform_patch_paths(patch: str, replacements: list[tuple[str, str]]) -> str:
    if not patch.strip() or not replacements:
        return patch

    from repo_convert.paths import transform_path

    transformed_lines: list[str] = []
    for line in patch.splitlines(keepends=True):
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                old_path = transform_path(parts[2][2:], replacements)
                new_path = transform_path(parts[3][2:], replacements)
                transformed_lines.append(
                    f"diff --git a/{old_path} b/{new_path}\n"
                )
                continue
        if line.startswith("--- ") or line.startswith("+++ "):
            prefix = line[:4]
            path = line[4:].strip()
            if path == "/dev/null":
                transformed_lines.append(line)
            else:
                transformed_lines.append(f"{prefix}{transform_path(path, replacements)}\n")
            continue
        if line.startswith("rename from "):
            path = transform_path(line[len("rename from ") :].strip(), replacements)
            transformed_lines.append(f"rename from {path}\n")
            continue
        if line.startswith("rename to "):
            path = transform_path(line[len("rename to ") :].strip(), replacements)
            transformed_lines.append(f"rename to {path}\n")
            continue
        transformed_lines.append(line)
    return "".join(transformed_lines)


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
    return transform_patch_paths("".join(sections), replacements)


def _target_section_path(section: str, replacements: list[tuple[str, str]]) -> str | None:
    from repo_convert.paths import transform_path

    path = _section_path(section)
    if not path:
        return None
    return transform_path(path, replacements)


def _image_patch_op(section: str) -> str:
    if "+++ /dev/null" in section or "deleted file mode" in section:
        return "delete"
    if "--- /dev/null" in section or "new file mode" in section:
        return "add"
    return "modify"


def neutralize_image_binary_patches(
    patch: str,
    replacements: list[tuple[str, str]],
) -> tuple[str, list[tuple[str, str]]]:
    from repo_convert.images import is_image_path

    if not patch.strip():
        return "", []

    image_ops: list[tuple[str, str]] = []
    kept_sections: list[str] = []
    for section in split_patch_sections(patch):
        target_path = _target_section_path(section, replacements)
        if BINARY_RE.search(section):
            if target_path and is_image_path(target_path):
                image_ops.append((target_path, _image_patch_op(section)))
            continue
        if target_path and is_image_path(target_path):
            image_ops.append((target_path, _image_patch_op(section)))
            continue
        kept_sections.append(section)

    return "".join(kept_sections), image_ops


def prepare_commit_patch(
    repo: Path,
    commit: str,
    base_commit: str | None,
    exclude_args: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
    *,
    remove_comments: bool = False,
    placeholder_images: bool = False,
) -> tuple[str, list[tuple[str, str]]]:
    raw_patch = get_commit_patch(repo, commit, base_commit, exclude_args)
    if not remove_comments:
        patch = transform_patch(raw_patch, replacements, exclude_globs)
    else:
        patch = build_comment_aware_patch(
            repo,
            commit,
            base_commit,
            exclude_args,
            replacements,
            exclude_globs,
            raw_patch,
        )

    if placeholder_images:
        return neutralize_image_binary_patches(patch, replacements)
    return patch, []


def build_comment_aware_patch(
    repo: Path,
    commit: str,
    base_commit: str | None,
    exclude_args: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
    raw_patch: str,
) -> str:
    filtered_raw = filter_patch(raw_patch, exclude_globs)
    raw_sections = {
        _section_path(section): section
        for section in split_patch_sections(filtered_raw)
        if _section_path(section)
    }

    changed_paths = list_changed_paths(repo, commit, base_commit, exclude_args)
    submodule_roots = _submodule_transition_roots(
        repo,
        commit,
        base_commit,
        changed_paths,
    )

    sections: list[str] = []
    for old_path, new_path in changed_paths:
        if _skip_changed_path(
            repo,
            commit,
            base_commit,
            old_path,
            new_path,
            submodule_roots,
        ):
            continue

        rel_paths = {path for path in (old_path, new_path) if path}
        if any(_matches_excluded_path(path, exclude_globs) for path in rel_paths):
            continue

        if old_path and new_path and old_path != new_path:
            sections.extend(
                _build_file_diffs(
                    repo,
                    base_commit,
                    commit,
                    old_path,
                    old_path,
                    None,
                    replacements,
                    raw_sections,
                )
            )
            sections.extend(
                _build_file_diffs(
                    repo,
                    base_commit,
                    commit,
                    new_path,
                    None,
                    new_path,
                    replacements,
                    raw_sections,
                )
            )
            continue

        output_path = new_path or old_path
        if not output_path:
            continue

        read_old = old_path or output_path
        read_new = new_path or output_path
        sections.extend(
            _build_file_diffs(
                repo,
                base_commit,
                commit,
                output_path,
                read_old if base_commit else None,
                read_new,
                replacements,
                raw_sections,
            )
        )

    return transform_patch_paths("".join(sections), replacements)


def _build_file_diffs(
    repo: Path,
    base_commit: str | None,
    commit: str,
    diff_path: str,
    old_read_path: str | None,
    new_read_path: str | None,
    replacements: list[tuple[str, str]],
    raw_sections: dict[str, str],
) -> list[str]:
    old_blob = (
        read_file_at_commit(repo, base_commit, old_read_path)
        if base_commit and old_read_path
        else None
    )
    new_blob = (
        read_file_at_commit(repo, commit, new_read_path)
        if new_read_path
        else None
    )

    if _is_binary_blob(old_blob) or _is_binary_blob(new_blob):
        section = raw_sections.get(diff_path)
        if section:
            transformed = apply_replacements(section, replacements)
            return [transform_patch_paths(transformed, replacements)]
        return []

    old_text = _transform_file_text(
        old_blob,
        old_read_path or diff_path,
        replacements,
    )
    new_text = _transform_file_text(
        new_blob,
        new_read_path or diff_path,
        replacements,
    )
    from repo_convert.paths import transform_path

    old_exists = (
        base_commit is not None
        and old_read_path is not None
        and tree_entry_type(repo, base_commit, old_read_path) == "blob"
    )
    target_path = transform_path(diff_path, replacements)
    section = _unified_diff(target_path, old_text, new_text, old_exists=old_exists)
    return [section] if section else []


def _section_path(section: str) -> str | None:
    for line in section.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                return parts[3][2:]
    return None


def _is_binary_blob(data: bytes | None) -> bool:
    if not data:
        return False
    return b"\0" in data[:8192]


def _transform_file_text(
    data: bytes | None,
    rel_path: str,
    replacements: list[tuple[str, str]],
) -> str:
    if data is None:
        return ""
    text = data.decode("utf-8", errors="replace")
    text = apply_replacements(text, replacements)
    return strip_comments_from_file(text, rel_path)


def _unified_diff(
    rel_path: str,
    old_text: str,
    new_text: str,
    *,
    old_exists: bool = False,
) -> str:
    if old_text == new_text:
        return ""

    is_new = not old_exists and bool(new_text)
    is_deleted = old_exists and not new_text

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp = Path(tmp_dir)
        old_file = tmp / "old" / rel_path
        new_file = tmp / "new" / rel_path
        old_file.parent.mkdir(parents=True, exist_ok=True)
        new_file.parent.mkdir(parents=True, exist_ok=True)
        old_file.write_text(old_text, encoding="utf-8", newline="\n")
        new_file.write_text(new_text, encoding="utf-8", newline="\n")

        if is_new:
            left, right = "/dev/null", str(new_file)
        elif is_deleted:
            left, right = str(old_file), "/dev/null"
        else:
            left, right = str(old_file), str(new_file)

        result = subprocess.run(
            ["git", "diff", "--no-index", "--patch", left, right],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    return _normalize_git_diff_output(result.stdout, rel_path)


def _normalize_git_diff_output(diff_body: str, rel_path: str) -> str:
    if not diff_body.strip():
        return ""

    normalized_lines: list[str] = []
    for line in diff_body.splitlines(keepends=True):
        if line.startswith("diff --git "):
            normalized_lines.append(f"diff --git a/{rel_path} b/{rel_path}\n")
            continue
        if line.startswith("--- "):
            normalized_lines.append(
                f"--- /dev/null\n"
                if "/dev/null" in line
                else f"--- a/{rel_path}\n"
            )
            continue
        if line.startswith("+++ "):
            normalized_lines.append(
                f"+++ /dev/null\n"
                if "/dev/null" in line
                else f"+++ b/{rel_path}\n"
            )
            continue
        normalized_lines.append(line)

    return "".join(normalized_lines)
