from __future__ import annotations

import shutil
from pathlib import Path

from repo_convert.config import Config
from repo_convert.git import (
    GitError,
    apply_patch,
    commit_info,
    create_commit,
    get_commit_patch,
    has_staged_changes,
    init_repo,
    list_commits,
    run_git,
)
from repo_convert.ollama import MessageRewriter, OllamaError
from repo_convert.patch import apply_replacements, transform_patch


class Converter:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.message_rewriter: MessageRewriter | None = None
        if config.ollama and config.ollama.enabled:
            self.message_rewriter = MessageRewriter(config.ollama)

    def _exclude_args(self) -> list[str]:
        args = ["."]
        for pattern in self.config.exclude_globs:
            args.append(f":(exclude){pattern}")
        return args

    def _transform_message(self, message: str, *, dry_run: bool = False) -> str:
        message = apply_replacements(message, self.config.replacements)
        if not self.message_rewriter:
            return message
        if dry_run and not self.config.ollama.rewrite_in_dry_run:
            return message
        return self.message_rewriter.rewrite(message)

    def _ensure_message_rewriter(self) -> None:
        if self.message_rewriter:
            self.message_rewriter.verify_connection()

    def prepare_target(self, *, force: bool) -> None:
        target = self.config.target_repo
        if target.exists():
            if not force:
                raise GitError(
                    f"Target repository already exists: {target}. "
                    "Use --force to remove it first."
                )
            if (target / ".git").exists():
                shutil.rmtree(target)
            elif target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()

        init_repo(target)

    def convert(
        self,
        *,
        start_at: int = 0,
        limit: int | None = None,
        dry_run: bool = False,
    ) -> dict[str, int]:
        source = self.config.source_repo
        target = self.config.target_repo
        exclude_args = self._exclude_args()

        if not source.exists():
            raise GitError(f"Source repository not found: {source}")

        self._ensure_message_rewriter()

        commits = list_commits(source, skip_merges=self.config.skip_merge_commits)
        if start_at:
            commits = commits[start_at:]
        if limit is not None:
            commits = commits[:limit]

        stats = {
            "total": len(commits),
            "applied": 0,
            "skipped_empty": 0,
            "failed": 0,
            "messages_rewritten": 0,
            "messages_cached": 0,
            "messages_fallback": 0,
        }

        for index, commit in enumerate(commits, start=1):
            info = commit_info(source, commit)
            raw_patch = get_commit_patch(source, commit, info["parents"], exclude_args)
            patch = transform_patch(
                raw_patch,
                self.config.replacements,
                self.config.exclude_globs,
            )

            message = self._transform_message(info["subject"], dry_run=dry_run)
            progress = f"[{index}/{stats['total']}] {commit[:8]} {message[:72]}"

            if not patch.strip():
                stats["skipped_empty"] += 1
                print(f"{progress} -> skipped (no code changes)")
                continue

            if dry_run:
                file_count = patch.count("diff --git ")
                print(f"{progress} -> dry-run ({file_count} file(s))")
                stats["applied"] += 1
                continue

            try:
                apply_patch(target, patch)
                if not has_staged_changes(target):
                    stats["skipped_empty"] += 1
                    print(f"{progress} -> skipped (patch produced no staged changes)")
                    continue

                commit_date = info["author_date"] if self.config.preserve_commit_dates else None
                create_commit(
                    target,
                    message,
                    self.config.author.name,
                    self.config.author.email,
                    commit_date,
                )
                stats["applied"] += 1
                print(f"{progress} -> committed")
            except GitError as exc:
                stats["failed"] += 1
                print(f"{progress} -> FAILED: {exc}")
                raise

        if self.message_rewriter:
            stats["messages_rewritten"] = self.message_rewriter.stats["rewritten"]
            stats["messages_cached"] = self.message_rewriter.stats["cached"]
            stats["messages_fallback"] = self.message_rewriter.stats["fallback"]

        return stats

    def show_status(self) -> None:
        source = self.config.source_repo
        commits = list_commits(source, skip_merges=self.config.skip_merge_commits)
        print(f"Source: {source}")
        print(f"Target: {self.config.target_repo}")
        print(f"Commits: {len(commits)}")
        print(f"Author: {self.config.author.name} <{self.config.author.email}>")
        print(f"Replacements: {len(self.config.replacements)}")
        print(f"Excluded globs: {', '.join(self.config.exclude_globs)}")
        print(f"Skip merge commits: {self.config.skip_merge_commits}")
        if self.config.ollama:
            print(f"Ollama rewrite: {self.config.ollama.enabled}")
            if self.config.ollama.enabled:
                print(f"Ollama model: {self.config.ollama.model}")
                print(f"Ollama URL: {self.config.ollama.base_url}")
                if self.config.ollama.cache_file:
                    print(f"Message cache: {self.config.ollama.cache_file}")

        if commits:
            first = commit_info(source, commits[0])
            last = commit_info(source, commits[-1])
            print(f"First commit: {first['hash'][:8]} ({first['subject']})")
            print(f"Last commit:  {last['hash'][:8]} ({last['subject']})")

        if self.config.target_repo.exists() and (self.config.target_repo / ".git").exists():
            target_count = len(list_commits(self.config.target_repo))
            print(f"Target commits: {target_count}")
