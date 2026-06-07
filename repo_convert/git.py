from __future__ import annotations

import os
import subprocess
import tempfile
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


def read_file_at_commit(repo: Path, commit: str, rel_path: str) -> bytes | None:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{rel_path}"],
        capture_output=True,
    )
    if result.returncode != 0:
        return None
    return result.stdout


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
        run_git(repo, ["init"])
    run_git(repo, ["checkout", "-B", "main"])


def apply_patch(repo: Path, patch: str) -> None:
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
