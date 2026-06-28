from __future__ import annotations

from pathlib import Path

from repo_convert.patch import _matches_excluded_path, _matches_keep_path


def transform_path(path: str, replacements: list[tuple[str, str]]) -> str:
    from repo_convert.patch import apply_replacements

    return apply_replacements(path.replace("\\", "/"), replacements)


def _build_path_map(
    tracked_paths: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
    *,
    keep_dirs: list[str] | None = None,
) -> dict[str, str]:
    keep_dirs = keep_dirs or []
    path_map: dict[str, str] = {}
    for path in tracked_paths:
        if _matches_keep_path(path, keep_dirs):
            continue
        if _matches_excluded_path(path, exclude_globs):
            continue
        new_path = transform_path(path, replacements)
        if new_path == path:
            continue
        if _matches_excluded_path(new_path, exclude_globs):
            continue
        path_map[path] = new_path
    return path_map


def collect_path_renames(
    tracked_paths: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
    *,
    keep_dirs: list[str] | None = None,
) -> list[tuple[str, str]]:
    keep_dirs = keep_dirs or []
    path_map = _build_path_map(tracked_paths, replacements, exclude_globs, keep_dirs=keep_dirs)
    if not path_map:
        return []

    handled: set[str] = set()
    renames: list[tuple[str, str]] = []

    directory_candidates: dict[str, str] = {}
    for old_path, new_path in path_map.items():
        if "/" not in old_path:
            continue
        old_dir = old_path.rsplit("/", 1)[0]
        new_dir = new_path.rsplit("/", 1)[0]
        expected_dir = transform_path(old_dir, replacements)
        if expected_dir != old_dir and expected_dir == new_dir:
            directory_candidates[old_dir] = expected_dir

    for old_dir, new_dir in sorted(
        directory_candidates.items(),
        key=lambda item: item[0].count("/"),
    ):
        if any(old_dir.startswith(f"{parent}/") for parent, _ in renames):
            continue
        children = [
            path
            for path in path_map
            if path == old_dir or path.startswith(f"{old_dir}/")
        ]
        if not children:
            continue
        if not all(
            path_map[path] == transform_path(path, replacements) for path in children
        ):
            continue

        renames.append((old_dir, new_dir))
        handled.update(children)

    for old_path, new_path in path_map.items():
        if old_path in handled:
            continue
        if any(old_path.startswith(f"{old_dir}/") for old_dir, _ in renames):
            continue
        renames.append((old_path, new_path))

    renames.sort(key=lambda pair: pair[0].count("/"))
    return renames


def trim_keep_only_files(
    repo: Path,
    keep_only: dict[str, list[str]],
    replacements: list[tuple[str, str]],
) -> int:
    if not keep_only:
        return 0

    from repo_convert.git import list_tracked_files, run_git

    rules: list[tuple[str, set[str]]] = []
    for source_dir, filenames in keep_only.items():
        target_dir = transform_path(source_dir.rstrip("/").replace("\\", "/"), replacements)
        rules.append((target_dir, set(filenames)))

    removed = 0
    for rel_path in list(list_tracked_files(repo)):
        for target_dir, keep_names in rules:
            if rel_path == target_dir:
                relative = ""
            elif rel_path.startswith(f"{target_dir}/"):
                relative = rel_path[len(target_dir) + 1 :]
            else:
                continue

            if relative not in keep_names:
                run_git(repo, ["rm", "-rf", "--", rel_path])
                removed += 1
            break

    return removed
