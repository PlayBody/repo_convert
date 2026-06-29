from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from repo_convert.config import Author, Config, WeightedAuthorPicker
from repo_convert.git import (
    GitError,
    apply_patch,
    bootstrap_target_from_source,
    commit_info,
    create_commit,
    ensure_main_branch,
    first_parent,
    has_staged_changes,
    init_repo,
    list_commits,
    list_tracked_files,
    is_ancestor,
    is_merge_commit,
    optimize_repo,
    rename_tracked_paths,
    resolve_commit_index,
    materialize_keep_dirs_at_commit,
    sync_target_worktree_from_source,
    target_has_commits,
)
from repo_convert.messages import (
    is_rename_subject,
    prepare_commit_message,
    strip_doc_references,
)
from repo_convert.paths import collect_path_renames, trim_keep_only_files
from repo_convert.message_rewrite import (
    active_rewrite_settings,
    create_message_rewriter,
    rewrite_provider_name,
)
from repo_convert.patch import (
    apply_replacements,
    count_patch_change_lines,
    prepare_commit_patch,
    patch_only_touches_keep,
    _matches_keep_path,
)
from repo_convert.images import apply_image_patch_ops, replace_staged_images


def _elapsed_suffix(started_at: float) -> str:
    return f" ({time.perf_counter() - started_at:.2f}s)"


@dataclass
class _PendingBatch:
    commits: list[str] = field(default_factory=list)
    subjects: list[str] = field(default_factory=list)
    author_dates: list[str] = field(default_factory=list)
    line_count: int = 0
    patches: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)


class Converter:
    def __init__(self, config: Config) -> None:
        self.config = config
        self.author_picker = WeightedAuthorPicker(config.authors)
        self.message_rewriter = create_message_rewriter(config)
        self.rewrite_settings = active_rewrite_settings(config)

    def _exclude_args(self) -> list[str]:
        args = ["."]
        for pattern in self.config.exclude_globs:
            args.append(f":(exclude){pattern}")
        return args

    def _pick_author(self) -> Author:
        return self.author_picker.pick()

    def _finalize_message(self, message: str) -> str:
        sanitized = strip_doc_references(message, self.config.exclude_globs)
        return sanitized or "chore: code maintenance"

    def _transform_message(self, message: str, *, dry_run: bool = False) -> str:
        message = prepare_commit_message(
            [message],
            self.config.replacements,
            self.config.exclude_globs,
        )
        if self.message_rewriter and not (
            dry_run and self.rewrite_settings and not self.rewrite_settings.rewrite_in_dry_run
        ):
            message = self.message_rewriter.rewrite(message)
        return self._finalize_message(message)

    def _combine_messages(self, subjects: list[str], *, dry_run: bool = False) -> str:
        message = prepare_commit_message(
            subjects,
            self.config.replacements,
            self.config.exclude_globs,
        )
        if self.message_rewriter and not (
            dry_run and self.rewrite_settings and not self.rewrite_settings.rewrite_in_dry_run
        ):
            message = self.message_rewriter.rewrite(message)
        return self._finalize_message(message)

    def _ensure_message_rewriter(self) -> None:
        if self.message_rewriter:
            self.message_rewriter.verify_connection()

    def _rename_matching_paths(self, target: Path) -> int:
        if not self.config.rename_paths or not self.config.replacements:
            return 0

        total = 0
        while True:
            renames = collect_path_renames(
                list_tracked_files(target),
                self.config.replacements,
                self.config.exclude_globs,
                keep_dirs=self.config.keep,
            )
            if not renames:
                break
            applied = rename_tracked_paths(target, renames)
            if applied == 0:
                break
            total += applied
        return total

    def _trim_keep_only_files(self, target: Path) -> int:
        if not self.config.keep_only_files:
            return 0

        return trim_keep_only_files(
            target,
            self.config.keep_only_files,
            self.config.replacements,
        )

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

    def _window_start_index(self, source: Path, all_commits: list[str]) -> int:
        if self.config.convert_from:
            return resolve_commit_index(
                source,
                self.config.convert_from,
                all_commits,
            )
        if self.config.tail_commits:
            return max(0, len(all_commits) - self.config.tail_commits)
        return 0

    def _prepare_patch(
        self,
        source: Path,
        commit: str,
        exclude_args: list[str],
    ) -> tuple[str, list[tuple[str, str]]]:
        patch_base = first_parent(source, commit)
        return prepare_commit_patch(
            source,
            commit,
            patch_base,
            exclude_args,
            self.config.replacements,
            self.config.exclude_globs,
            remove_comments=self.config.remove_comments,
            placeholder_images=self.config.placeholder_images,
            keep_dirs=self.config.keep,
        )

    def _commit_batch(
        self,
        *,
        source: Path,
        target: Path,
        batch: _PendingBatch,
        exclude_args: list[str],
        dry_run: bool,
        replay_base: str | None = None,
    ) -> tuple[str, str, int]:
        batch_started = time.perf_counter()
        last_commit = batch.commits[-1]
        if dry_run:
            patch_parts: list[str] = []
            image_ops: list[tuple[str, str]] = []
            for index, commit in enumerate(batch.commits):
                if index < len(batch.patches):
                    patch, ops = batch.patches[index]
                else:
                    patch, ops = self._prepare_patch(source, commit, exclude_args)
                if patch.strip():
                    patch_parts.append(patch)
                image_ops.extend(ops)
            patch = "".join(patch_parts)
            if not patch.strip() and not image_ops:
                raise GitError(
                    f"Combined patch for commits ending at {last_commit[:8]} is empty"
                )
            message = self._combine_messages(batch.subjects, dry_run=dry_run)
            author = self._pick_author()
            source_label = batch.commits[0][:8]
            if len(batch.commits) > 1:
                source_label = f"{batch.commits[0][:8]}..{last_commit[:8]}"
            progress = f"{source_label} {message[:72]}"
            if len(batch.commits) > 1:
                progress = f"[combined x{len(batch.commits)}] {progress}"
            file_count = patch.count("diff --git ")
            line_count = count_patch_change_lines(patch)
            print(
                f"{progress} -> dry-run "
                f"({file_count} file(s), {line_count} line(s), {author.name})"
                f"{_elapsed_suffix(batch_started)}"
            )
            return last_commit, progress, 0

        images_replaced = 0
        running_base = replay_base
        for index, commit in enumerate(batch.commits):
            patch_base = first_parent(source, commit)
            if patch_base and patch_base != running_base:
                if is_merge_commit(source, patch_base):
                    sync_seconds = sync_target_worktree_from_source(
                        target,
                        source,
                        patch_base,
                        exclude_globs=self.config.exclude_globs,
                        replacements=self.config.replacements,
                        keep_only_files=self.config.keep_only_files or None,
                        remove_comments=self.config.remove_comments,
                        placeholder_images=self.config.placeholder_images,
                        keep_dirs=self.config.keep,
                    )
                    if sync_seconds >= 1.0:
                        print(
                            f"  synced worktree to {patch_base[:8]} "
                            f"({sync_seconds:.2f}s)"
                        )
                elif running_base and is_ancestor(source, patch_base, running_base):
                    running_base = commit
                    continue
                else:
                    sync_seconds = sync_target_worktree_from_source(
                        target,
                        source,
                        patch_base,
                        exclude_globs=self.config.exclude_globs,
                        replacements=self.config.replacements,
                        keep_only_files=self.config.keep_only_files or None,
                        remove_comments=self.config.remove_comments,
                        placeholder_images=self.config.placeholder_images,
                        keep_dirs=self.config.keep,
                    )
                    if sync_seconds >= 1.0:
                        print(
                            f"  synced worktree to {patch_base[:8]} "
                            f"({sync_seconds:.2f}s)"
                        )

            if index < len(batch.patches):
                patch, image_ops = batch.patches[index]
            else:
                patch, image_ops = self._prepare_patch(source, commit, exclude_args)
            if not patch.strip() and not image_ops:
                continue
            if (
                self.config.keep
                and patch.strip()
                and not image_ops
                and patch_only_touches_keep(patch, self.config.keep)
            ):
                materialize_keep_dirs_at_commit(
                    target,
                    source,
                    commit,
                    self.config.keep,
                )
            else:
                apply_patch(
                    target,
                    patch,
                    keep_only_files=self.config.keep_only_files,
                    replacements=self.config.replacements,
                )
                if self.config.placeholder_images:
                    images_replaced += apply_image_patch_ops(target, image_ops)
                    images_replaced += replace_staged_images(target)
            running_base = commit

        message = self._combine_messages(batch.subjects, dry_run=dry_run)
        author = self._pick_author()
        commit_date = (
            batch.author_dates[-1]
            if self.config.preserve_commit_dates
            else None
        )
        source_label = batch.commits[0][:8]
        if len(batch.commits) > 1:
            source_label = f"{batch.commits[0][:8]}..{last_commit[:8]}"
        progress = f"{source_label} {message[:72]}"
        if len(batch.commits) > 1:
            progress = f"[combined x{len(batch.commits)}] {progress}"

        paths_renamed = self._rename_matching_paths(target)
        files_trimmed = self._trim_keep_only_files(target)
        if not has_staged_changes(target):
            print(
                f"{progress} -> skipped (no applicable changes)"
                f"{_elapsed_suffix(batch_started)}"
            )
            return last_commit, progress, paths_renamed

        create_commit(
            target,
            message,
            author.name,
            author.email,
            commit_date,
        )
        print(f"{progress} -> committed ({author.name}){_elapsed_suffix(batch_started)}")
        if paths_renamed:
            print(f"  renamed {paths_renamed} path(s)")
        if files_trimmed:
            print(f"  trimmed {files_trimmed} file(s) (keep_only_files)")
        if images_replaced:
            print(f"  replaced {images_replaced} image(s) with 1x1 placeholder(s)")
        return last_commit, progress, paths_renamed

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
        combine_threshold = self.config.combine_commits_below_lines

        if not source.exists():
            raise GitError(f"Source repository not found: {source}")

        if not dry_run and target.exists() and (target / ".git").exists():
            ensure_main_branch(target)

        self._ensure_message_rewriter()

        all_commits = list_commits(source, skip_merges=self.config.skip_merge_commits)
        window_start = self._window_start_index(source, all_commits)
        if start_at == 0:
            start_at = window_start

        last_applied: str | None = None
        if start_at:
            if start_at >= len(all_commits):
                raise GitError(
                    f"start index {start_at} is out of range; source has {len(all_commits)} commits"
                )
            last_applied = all_commits[start_at - 1]
            commits = all_commits[start_at:]
            if not dry_run and not target_has_commits(target):
                base_info = commit_info(source, last_applied)
                author = self._pick_author()
                print(
                    "Bootstrapping target from source commit "
                    f"{last_applied[:8]} ({base_info['subject'][:60]})"
                )
                bootstrap_target_from_source(
                    target,
                    source,
                    last_applied,
                    exclude_globs=self.config.exclude_globs,
                    replacements=self.config.replacements,
                    keep_only_files=self.config.keep_only_files or None,
                    remove_comments=self.config.remove_comments,
                    placeholder_images=self.config.placeholder_images,
                    keep_dirs=self.config.keep,
                    author_name=author.name,
                    author_email=author.email,
                )
                self._rename_matching_paths(target)
            elif not dry_run and target_has_commits(target):
                print(
                    "Aligning target tree with source commit "
                    f"{last_applied[:8]} before resume..."
                )
                sync_seconds = sync_target_worktree_from_source(
                    target,
                    source,
                    last_applied,
                    exclude_globs=self.config.exclude_globs,
                    replacements=self.config.replacements,
                    keep_only_files=self.config.keep_only_files or None,
                    remove_comments=self.config.remove_comments,
                    placeholder_images=self.config.placeholder_images,
                    keep_dirs=self.config.keep,
                )
                print(f"  alignment finished ({sync_seconds:.2f}s)")
        else:
            commits = all_commits
        if limit is not None:
            commits = commits[:limit]

        stats = {
            "total": len(commits),
            "applied": 0,
            "skipped_empty": 0,
            "failed": 0,
            "merged_source_commits": 0,
            "paths_renamed": 0,
            "messages_rewritten": 0,
            "messages_cached": 0,
            "messages_fallback": 0,
        }

        tree_source_tip: str | None = last_applied

        pending: _PendingBatch | None = None

        def flush_pending() -> None:
            nonlocal pending, last_applied, tree_source_tip
            if pending is None:
                return

            merged_count = len(pending.commits)
            try:
                last_commit, _, paths_renamed = self._commit_batch(
                    source=source,
                    target=target,
                    batch=pending,
                    exclude_args=exclude_args,
                    dry_run=dry_run,
                    replay_base=tree_source_tip,
                )
            except GitError:
                raise

            last_applied = last_commit
            tree_source_tip = last_commit
            stats["applied"] += 1
            stats["paths_renamed"] += paths_renamed
            if merged_count > 1:
                stats["merged_source_commits"] += merged_count
            pending = None

        for index, commit in enumerate(commits, start=1):
            commit_started = time.perf_counter()
            info = commit_info(source, commit)
            patch, image_ops = self._prepare_patch(source, commit, exclude_args)

            display_message = apply_replacements(
                info["subject"],
                self.config.replacements,
            )
            progress = f"[{index}/{stats['total']}] {commit[:8]} {display_message[:72]}"

            if not patch.strip() and not image_ops:
                stats["skipped_empty"] += 1
                print(f"{progress} -> skipped (no code changes){_elapsed_suffix(commit_started)}")
                last_applied = commit
                if tree_source_tip is None:
                    tree_source_tip = commit
                continue

            patch_parent = first_parent(source, commit)
            if patch_parent is None and tree_source_tip is not None:
                stats["skipped_orphan"] = stats.get("skipped_orphan", 0) + 1
                print(f"{progress} -> skipped (orphan commit){_elapsed_suffix(commit_started)}")
                last_applied = commit
                continue

            replay_tip = (
                pending.commits[-1]
                if pending is not None and pending.commits
                else tree_source_tip
            )
            if patch_parent and replay_tip and patch_parent != replay_tip:
                if is_merge_commit(source, patch_parent):
                    flush_pending()
                elif is_ancestor(source, patch_parent, replay_tip):
                    stats["skipped_branch"] = stats.get("skipped_branch", 0) + 1
                    print(f"{progress} -> skipped (side branch){_elapsed_suffix(commit_started)}")
                    last_applied = commit
                    continue
                else:
                    flush_pending()

            line_count = count_patch_change_lines(patch)
            if image_ops:
                line_count += len(image_ops)
            rename_subject = is_rename_subject(
                apply_replacements(info["subject"], self.config.replacements)
            )
            is_modest = combine_threshold > 0 and (
                line_count < combine_threshold or rename_subject
            )

            if is_modest:
                if pending is None:
                    pending = _PendingBatch()
                pending.commits.append(commit)
                pending.subjects.append(info["subject"])
                pending.author_dates.append(info["author_date"])
                pending.patches.append((patch, image_ops))
                pending.line_count += line_count
                queue_note = "rename, " if rename_subject else ""
                print(
                    f"{progress} -> queued ({queue_note}{line_count} lines, "
                    f"batch {pending.line_count}/{combine_threshold}){_elapsed_suffix(commit_started)}"
                )
                if pending.line_count >= combine_threshold:
                    flush_pending()
                continue

            flush_pending()

            batch = _PendingBatch(
                commits=[commit],
                subjects=[info["subject"]],
                author_dates=[info["author_date"]],
                line_count=line_count,
                patches=[(patch, image_ops)],
            )
            try:
                last_commit, _, paths_renamed = self._commit_batch(
                    source=source,
                    target=target,
                    batch=batch,
                    exclude_args=exclude_args,
                    dry_run=dry_run,
                    replay_base=tree_source_tip,
                )
            except GitError as exc:
                stats["failed"] += 1
                print(f"{progress} -> FAILED: {exc}{_elapsed_suffix(commit_started)}")
                raise

            last_applied = last_commit
            tree_source_tip = last_commit

            stats["applied"] += 1
            stats["paths_renamed"] += paths_renamed

        flush_pending()

        if self.message_rewriter:
            stats["messages_rewritten"] = self.message_rewriter.stats["rewritten"]
            stats["messages_cached"] = self.message_rewriter.stats["cached"]
            stats["messages_fallback"] = self.message_rewriter.stats["fallback"]
            flush_cache = getattr(self.message_rewriter, "flush_cache", None)
            if callable(flush_cache):
                flush_cache()

        if not dry_run:
            print()
            print("Ensuring default branch is main...")
            ensure_main_branch(target)
            print("Optimizing target repository...")
            print("Running git fsck")
            optimize_repo(target)
            print("Target repository optimized (git fsck + git gc --prune=now).")

        return stats

    def show_status(self) -> None:
        source = self.config.source_repo
        commits = list_commits(source, skip_merges=self.config.skip_merge_commits)
        print(f"Source: {source}")
        print(f"Target: {self.config.target_repo}")
        print(f"Commits: {len(commits)}")
        print(f"Authors: {len(self.config.authors)}")
        for author in self.config.authors:
            print(f"  - {author.name} <{author.email}> (weight {author.weight})")
        print(f"Replacements: {len(self.config.replacements)}")
        print(f"Excluded globs: {', '.join(self.config.exclude_globs)}")
        print(f"Skip merge commits: {self.config.skip_merge_commits}")
        print(f"Remove comments: {self.config.remove_comments}")
        print(
            "Combine commits below lines: "
            f"{self.config.combine_commits_below_lines}"
        )
        print(f"Rename paths from replacements: {self.config.rename_paths}")
        print(f"Placeholder images: {self.config.placeholder_images}")
        if self.config.keep:
            print(f"Keep unchanged: {', '.join(self.config.keep)}")
        if self.config.keep_only_files:
            print("Keep only files:")
            for directory, filenames in self.config.keep_only_files.items():
                print(f"  - {directory}: {', '.join(filenames)}")
        if self.config.convert_from:
            print(f"Convert from commit: {self.config.convert_from}")
        if self.config.tail_commits:
            window_start = max(0, len(commits) - self.config.tail_commits)
            print(
                f"Tail commits: {self.config.tail_commits} "
                f"(window starts at index {window_start}, commit {commits[window_start][:8]})"
            )
        rewrite_settings = active_rewrite_settings(self.config)
        provider = rewrite_provider_name(self.config)
        if rewrite_settings and provider:
            print(f"Message rewrite: {provider} ({rewrite_settings.enabled})")
            if rewrite_settings.enabled:
                print(f"Rewrite model: {rewrite_settings.model}")
                if provider == "openrouter":
                    key_env = getattr(self.config.openrouter, "api_key_env", "OPENROUTER_API_KEY")
                    print(f"OpenRouter API key env: {key_env}")
                elif self.config.ollama:
                    print(f"Ollama URL: {self.config.ollama.base_url}")
                if rewrite_settings.cache_file:
                    print(f"Message cache: {rewrite_settings.cache_file}")

        if commits:
            first = commit_info(source, commits[0])
            last = commit_info(source, commits[-1])
            print(f"First commit: {first['hash'][:8]} ({first['subject']})")
            print(f"Last commit:  {last['hash'][:8]} ({last['subject']})")

        if self.config.target_repo.exists() and (self.config.target_repo / ".git").exists():
            target_count = len(list_commits(self.config.target_repo))
            print(f"Target commits: {target_count}")
