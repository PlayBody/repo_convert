from __future__ import annotations

import os
import subprocess
import tarfile
import io
import tempfile
import time
from pathlib import Path


class GitError(RuntimeError):
    pass


def run_git(
    repo: Path,
    args: list[str],
    *,
    check: bool = True,
    input_text: str | None = None,
) -> str:
    command = ["git", "-C", str(repo), *args]
    result = subprocess.run(
        command,
        input=input_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and result.returncode != 0:
        stderr = result.stderr.strip()
        stdout = result.stdout.strip()
        detail = stderr or stdout or f"exit code {result.returncode}"
        raise GitError(f"git {' '.join(args)} failed: {detail}")
    return result.stdout


def list_commits(repo: Path, *, skip_merges: bool = False) -> list[str]:
    args = ["rev-list", "--reverse", "HEAD"]
    if skip_merges:
        args.insert(1, "--no-merges")
    output = run_git(repo, args)
    return [line.strip() for line in output.splitlines() if line.strip()]


def resolve_commit_index(repo: Path, ref: str, commits: list[str]) -> int:
    ref = ref.strip()
    if not ref:
        raise GitError("convert_from must not be empty")

    for index, commit in enumerate(commits):
        if commit == ref or commit.startswith(ref):
            return index

    try:
        resolved = run_git(repo, ["rev-parse", "--verify", ref]).strip()
    except GitError as exc:
        raise GitError(f"convert_from commit not found: {ref}") from exc

    for index, commit in enumerate(commits):
        if commit == resolved:
            return index

    raise GitError(
        f"convert_from {ref} resolves to {resolved[:8]}, "
        "which is not in the replay commit list"
    )


def target_has_commits(repo: Path) -> bool:
    if not (repo / ".git").exists():
        return False
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
    )
    return result.returncode == 0


def commit_info(repo: Path, commit: str) -> dict[str, str]:
    output = run_git(
        repo,
        [
            "show",
            "-s",
            "--format=%H%x00%P%x00%an%x00%ae%x00%ad%x00%s",
            "--date=iso-strict",
            commit,
        ],
    )
    parts = output.strip().split("\x00")
    if len(parts) != 6:
        raise GitError(f"Unexpected commit format for {commit}")

    return {
        "hash": parts[0],
        "parents": parts[1],
        "author_name": parts[2],
        "author_email": parts[3],
        "author_date": parts[4],
        "subject": parts[5],
    }


def first_parent(repo: Path, commit: str) -> str | None:
    parents = commit_info(repo, commit)["parents"].split()
    return parents[0] if parents and parents[0] else None


def is_merge_commit(repo: Path, commit: str) -> bool:
    return len(commit_info(repo, commit)["parents"].split()) > 1


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    result = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True,
    )
    return result.returncode == 0


def list_tree_blobs(repo: Path, commit: str) -> list[tuple[str, str]]:
    output = run_git(repo, ["ls-tree", "-r", commit])
    blobs: list[tuple[str, str]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        tab_parts = line.split("\t", 1)
        if len(tab_parts) == 2:
            meta, path = tab_parts
            mode_type_obj = meta.split()
            if len(mode_type_obj) >= 3 and mode_type_obj[1] == "blob":
                blobs.append((path, mode_type_obj[2]))
            continue
        parts = line.split(None, 3)
        if len(parts) >= 4 and parts[1] == "blob":
            blobs.append((parts[3], parts[2]))
    return blobs


def read_objects_batch(repo: Path, object_ids: list[str]) -> dict[str, bytes]:
    if not object_ids:
        return {}

    unique_ids = list(dict.fromkeys(object_ids))
    request = "".join(f"{object_id}\n" for object_id in unique_ids).encode()
    result = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=request,
        capture_output=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git cat-file --batch failed: {stderr}")

    contents: dict[str, bytes] = {}
    pos = 0
    stdout = result.stdout
    while pos < len(stdout):
        newline = stdout.find(b"\n", pos)
        if newline == -1:
            break
        header = stdout[pos:newline].decode("ascii", errors="replace")
        pos = newline + 1
        parts = header.split()
        if len(parts) < 3:
            continue
        object_id = parts[0]
        obj_type = parts[1]
        if obj_type == "missing":
            continue
        size = int(parts[2])
        contents[object_id] = stdout[pos : pos + size]
        pos += size
    return contents


def extract_source_tree_prefix(
    source: Path,
    commit: str,
    prefix: str,
    target: Path,
) -> None:
    prefix = prefix.rstrip("/")
    archive = subprocess.run(
        ["git", "-C", str(source), "archive", "--format=tar", commit, prefix],
        capture_output=True,
        check=False,
    )
    if archive.returncode != 0:
        stderr = archive.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"git archive failed for {prefix}: {stderr}")
    if not archive.stdout:
        return
    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
        tar.extractall(path=target, filter="data")


def read_file_at_commit(repo: Path, commit: str, rel_path: str) -> bytes | None:
    entry_type = tree_entry_type(repo, commit, rel_path)
    if entry_type in {"tree", "commit"}:
        return None

    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{rel_path}"],
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout


def tree_entry_type(repo: Path, commit: str, rel_path: str) -> str | None:
    output = run_git(
        repo,
        ["ls-tree", commit, "--", rel_path],
        check=False,
    )
    for line in output.splitlines():
        if not line.strip():
            continue
        tab_parts = line.split("\t", 1)
        if len(tab_parts) != 2 or tab_parts[1] != rel_path:
            continue
        mode_parts = tab_parts[0].split()
        if len(mode_parts) >= 2:
            return mode_parts[1]
    return None


def list_changed_paths(
    repo: Path,
    commit: str,
    base_commit: str | None,
    exclude_args: list[str],
) -> list[tuple[str | None, str | None]]:
    if base_commit:
        output = run_git(
            repo,
            ["diff", "--name-status", base_commit, commit, "--", *exclude_args],
            check=False,
        )
        pairs: list[tuple[str | None, str | None]] = []
        for line in output.splitlines():
            if not line.strip():
                continue
            parts = line.split("\t")
            status = parts[0]
            if status.startswith("R") or status.startswith("C"):
                pairs.append((parts[1], parts[2]))
            elif status == "D":
                pairs.append((parts[1], None))
            elif status == "A":
                pairs.append((None, parts[1]))
            else:
                pairs.append((parts[1], parts[1]))
        return pairs

    output = run_git(
        repo,
        ["ls-tree", "-r", "--name-only", commit],
        check=False,
    )
    return [(None, line.strip()) for line in output.splitlines() if line.strip()]


def list_changed_files(
    repo: Path,
    commit: str,
    base_commit: str | None,
    exclude_args: list[str],
) -> list[str]:
    paths: set[str] = set()
    for old_path, new_path in list_changed_paths(repo, commit, base_commit, exclude_args):
        if old_path:
            paths.add(old_path)
        if new_path:
            paths.add(new_path)
    return sorted(paths)


def get_commit_patch(
    repo: Path,
    commit: str,
    base_commit: str | None,
    exclude_args: list[str],
) -> str:
    if base_commit:
        return run_git(
            repo,
            ["diff", "--patch", "--binary", base_commit, commit, "--", *exclude_args],
            check=False,
        )

    return run_git(
        repo,
        ["show", "--pretty=format:", "--patch", "--binary", commit, "--", *exclude_args],
        check=False,
    )


def init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    if not (repo / ".git").exists():
        run_git(repo, ["init", "-b", "main"])
    ensure_main_branch(repo)


def ensure_main_branch(repo: Path) -> None:
    if not (repo / ".git").exists():
        raise GitError(f"Repository not initialized: {repo}")

    run_git(
        repo,
        ["config", "init.defaultBranch", "main"],
        check=False,
    )

    branches = run_git(
        repo,
        ["for-each-ref", "--format=%(refname:short)", "refs/heads"],
        check=False,
    )
    branch_names = {line.strip() for line in branches.splitlines() if line.strip()}

    if "master" in branch_names and "main" not in branch_names:
        run_git(repo, ["branch", "-m", "master", "main"])
        branch_names.remove("master")
        branch_names.add("main")
    elif "master" in branch_names and "main" in branch_names:
        run_git(repo, ["update-ref", "-d", "refs/heads/master"], check=False)

    head_check = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
        capture_output=True,
    )
    if head_check.returncode == 0:
        run_git(repo, ["checkout", "-B", "main"])
    run_git(
        repo,
        ["symbolic-ref", "HEAD", "refs/heads/main"],
        check=False,
    )


def list_tracked_files(repo: Path) -> list[str]:
    output = run_git(repo, ["ls-files", "-z"])
    if not output:
        return []
    return [path for path in output.split("\0") if path]


def is_tracked(repo: Path, path: str) -> bool:
    output = run_git(
        repo,
        ["ls-files", "--", path],
        check=False,
    )
    return bool(output.strip())


def rename_tracked_paths(repo: Path, renames: list[tuple[str, str]]) -> int:
    applied = 0
    for old_path, new_path in renames:
        old_on_disk = repo / old_path
        new_on_disk = repo / new_path
        if not old_on_disk.exists() or new_on_disk.exists():
            continue
        if old_on_disk.is_file() and not is_tracked(repo, old_path):
            continue
        run_git(repo, ["mv", old_path, new_path])
        applied += 1
    return applied


def apply_patch(
    repo: Path,
    patch: str,
    *,
    keep_only_files: dict[str, list[str]] | None = None,
    replacements: list[tuple[str, str]] | None = None,
) -> None:
    from repo_convert.patch import filter_patch_for_target

    tracked = set(list_tracked_files(repo))
    patch = filter_patch_for_target(
        patch,
        tracked,
        keep_only_files,
        replacements,
    )
    if not patch.strip():
        return

    normalized = patch.replace("\r\n", "\n").replace("\r", "\n")
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        suffix=".patch",
        delete=False,
    ) as handle:
        handle.write(normalized)
        patch_path = Path(handle.name)

    try:
        run_git(repo, ["apply", "--index", "--whitespace=nowarn", str(patch_path)])
    finally:
        patch_path.unlink(missing_ok=True)


def create_commit(
    repo: Path,
    message: str,
    author_name: str,
    author_email: str,
    author_date: str | None,
) -> None:
    env = os.environ.copy()
    if author_date:
        env["GIT_COMMITTER_DATE"] = author_date

    command = ["git", "-C", str(repo), "commit"]
    if author_date:
        command.extend(["--date", author_date])
    command.extend(
        [
            f"--author={author_name} <{author_email}>",
            "-m",
            message,
        ]
    )

    result = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        stderr = result.stderr.strip()
        raise GitError(f"git commit failed: {stderr}")


def has_staged_changes(repo: Path) -> bool:
    output = run_git(repo, ["diff", "--cached", "--name-only"])
    return bool(output.strip())


def list_staged_files(repo: Path) -> list[str]:
    output = run_git(repo, ["diff", "--cached", "--name-only"])
    return [line.strip() for line in output.splitlines() if line.strip()]


def stage_files(repo: Path, paths: list[str]) -> None:
    if paths:
        run_git(repo, ["add", "--", *paths])


def optimize_repo(repo: Path) -> None:
    run_git(repo, ["fsck"])
    run_git(repo, ["gc", "--prune=now"])


def materialize_source_commit_tree(
    target: Path,
    source: Path,
    base_commit: str,
    *,
    exclude_globs: list[str],
    replacements: list[tuple[str, str]],
    keep_only_files: dict[str, list[str]] | None = None,
    remove_comments: bool = False,
    placeholder_images: bool = False,
    keep_dirs: list[str] | None = None,
    clear_extra_tracked: bool = False,
) -> None:
    from repo_convert.comments import strip_comments_from_file
    from repo_convert.images import replace_image_bytes
    from repo_convert.patch import (
        _is_binary_blob,
        _matches_excluded_path,
        _matches_keep_path,
        apply_replacements,
    )
    from repo_convert.paths import transform_path, trim_keep_only_files

    keep_dirs = keep_dirs or []
    blobs = list_tree_blobs(source, base_commit)
    expected_paths: set[str] = set()
    archive_paths: set[str] = set()

    for keep_dir in keep_dirs:
        extract_source_tree_prefix(source, base_commit, keep_dir, target)
        prefix = keep_dir.rstrip("/")
        for rel_path, _ in blobs:
            if rel_path == prefix or rel_path.startswith(f"{prefix}/"):
                archive_paths.add(rel_path)
                expected_paths.add(rel_path)

    transform_items: list[tuple[str, str]] = []
    for rel_path, object_id in blobs:
        if rel_path in archive_paths:
            continue
        if _matches_excluded_path(rel_path, exclude_globs):
            continue
        if _matches_keep_path(rel_path, keep_dirs):
            expected_paths.add(rel_path)
            transform_items.append((rel_path, object_id))
            continue
        transform_items.append((rel_path, object_id))

    object_ids = [object_id for _, object_id in transform_items]
    blob_data = read_objects_batch(source, object_ids)

    for rel_path, object_id in transform_items:
        data = blob_data.get(object_id)
        if data is None:
            continue

        kept = _matches_keep_path(rel_path, keep_dirs)
        dst_rel = rel_path if kept else transform_path(rel_path, replacements)
        expected_paths.add(dst_rel)
        dst_path = target / dst_rel
        dst_path.parent.mkdir(parents=True, exist_ok=True)

        if _is_binary_blob(data):
            if placeholder_images and not kept:
                data = replace_image_bytes(dst_rel, data)
            dst_path.write_bytes(data)
            continue

        text = data.decode("utf-8", errors="replace")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not kept:
            text = apply_replacements(text, replacements)
            if remove_comments:
                text = strip_comments_from_file(text, dst_rel)
        dst_path.write_text(text, encoding="utf-8", newline="\n")

    if clear_extra_tracked:
        for rel_path in list_tracked_files(target):
            if rel_path not in expected_paths:
                run_git(target, ["rm", "-f", "--", rel_path])

    run_git(target, ["add", "-A"])
    if keep_only_files:
        trim_keep_only_files(target, keep_only_files, replacements)


def materialize_keep_dirs_at_commit(
    target: Path,
    source: Path,
    commit: str,
    keep_dirs: list[str],
) -> None:
    for keep_dir in keep_dirs:
        prefix = keep_dir.rstrip("/")
        extract_source_tree_prefix(source, commit, prefix, target)
        run_git(target, ["add", "--", prefix])


def sync_target_worktree_from_source(
    target: Path,
    source: Path,
    base_commit: str,
    *,
    exclude_globs: list[str],
    replacements: list[tuple[str, str]],
    keep_only_files: dict[str, list[str]] | None = None,
    remove_comments: bool = False,
    placeholder_images: bool = False,
    keep_dirs: list[str] | None = None,
) -> float:
    if target_has_commits(target):
        run_git(target, ["reset", "--hard", "HEAD"])
    started = time.perf_counter()
    materialize_source_commit_tree(
        target,
        source,
        base_commit,
        exclude_globs=exclude_globs,
        replacements=replacements,
        keep_only_files=keep_only_files,
        remove_comments=remove_comments,
        placeholder_images=placeholder_images,
        keep_dirs=keep_dirs,
        clear_extra_tracked=True,
    )
    return time.perf_counter() - started


def bootstrap_target_from_source(
    target: Path,
    source: Path,
    base_commit: str,
    *,
    exclude_globs: list[str],
    replacements: list[tuple[str, str]],
    keep_only_files: dict[str, list[str]] | None = None,
    remove_comments: bool = False,
    placeholder_images: bool = False,
    keep_dirs: list[str] | None = None,
    author_name: str,
    author_email: str,
) -> None:
    materialize_source_commit_tree(
        target,
        source,
        base_commit,
        exclude_globs=exclude_globs,
        replacements=replacements,
        keep_only_files=keep_only_files,
        remove_comments=remove_comments,
        placeholder_images=placeholder_images,
        keep_dirs=keep_dirs,
    )

    base_info = commit_info(source, base_commit)
    create_commit(
        target,
        f"bootstrap: snapshot before {base_commit[:8]}",
        author_name,
        author_email,
        base_info["author_date"],
    )
