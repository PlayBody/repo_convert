from __future__ import annotations

from repo_convert.patch import _matches_excluded_path


def transform_path(path: str, replacements: list[tuple[str, str]]) -> str:
    result = path.replace("\\", "/")
    for old, new in replacements:
        result = result.replace(old, new)
    return result


def _build_path_map(
    tracked_paths: list[str],
    replacements: list[tuple[str, str]],
    exclude_globs: list[str],
) -> dict[str, str]:
    path_map: dict[str, str] = {}
    for path in tracked_paths:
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
) -> list[tuple[str, str]]:
    path_map = _build_path_map(tracked_paths, replacements, exclude_globs)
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
