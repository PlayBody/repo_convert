#!/usr/bin/env python3
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from repo_convert.config import Config
from repo_convert.converter import Converter
from repo_convert.git import GitError
from repo_convert.message_rewrite import active_rewrite_settings, rewrite_provider_name
from repo_convert.ollama import RewriteError
from repo_convert.patch import apply_replacements


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Replay Git history into a new repository using git diff/apply, "
            "with keyword replacement, new author identity, and markdown exclusion."
        )
    )
    parser.add_argument(
        "config",
        type=Path,
        help="Path to JSON configuration file",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Remove existing target repository before converting",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect patches without writing to the target repository",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show configuration summary and exit",
    )
    parser.add_argument(
        "--start-at",
        type=int,
        default=0,
        help="Skip the first N commits in source history (default: 0)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process only N commits (useful for testing)",
    )
    parser.add_argument(
        "--test-rewrite",
        metavar="MESSAGE",
        help="Rewrite one commit message with configured provider and exit",
    )
    parser.add_argument(
        "--test-ollama",
        metavar="MESSAGE",
        help=argparse.SUPPRESS,
    )
    return parser


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = Config.from_json(args.config.resolve())
    except (OSError, ValueError, KeyError) as exc:
        print(f"Invalid configuration: {exc}", file=sys.stderr)
        return 2

    converter = Converter(config)

    test_message = args.test_rewrite or args.test_ollama
    if test_message:
        rewrite_settings = active_rewrite_settings(config)
        if not rewrite_settings or not rewrite_settings.enabled:
            print(
                "Enable message rewrite in your config first "
                "(openrouter.enabled: true or ollama.enabled: true).",
                file=sys.stderr,
            )
            return 2
        try:
            converter._ensure_message_rewriter()
            original = apply_replacements(test_message, config.replacements)
            rewritten = converter.message_rewriter.rewrite(original)
        except RewriteError as exc:
            provider = rewrite_provider_name(config) or "rewrite"
            print(f"{provider} error: {exc}", file=sys.stderr)
            return 1
        print(f"Provider:  {rewrite_provider_name(config)}")
        print(f"Original:  {original}")
        print(f"Rewritten: {rewritten}")
        return 0

    if args.status:
        converter.show_status()
        return 0

    if not args.dry_run:
        target = config.target_repo
        resuming = (
            args.start_at > 0
            and target.exists()
            and (target / ".git").exists()
        )
        if not resuming:
            converter.prepare_target(force=args.force)

    try:
        stats = converter.convert(
            start_at=args.start_at,
            limit=args.limit,
            dry_run=args.dry_run,
        )
    except RewriteError as exc:
        provider = rewrite_provider_name(config) or "rewrite"
        print(f"{provider} error: {exc}", file=sys.stderr)
        return 1
    except GitError as exc:
        print(f"Git error: {exc}", file=sys.stderr)
        return 1

    print()
    print(
        "Done. "
        f"applied={stats['applied']} "
        f"skipped_empty={stats['skipped_empty']} "
        f"merged_source={stats['merged_source_commits']} "
        f"paths_renamed={stats['paths_renamed']} "
        f"failed={stats['failed']}"
    )
    if stats.get("messages_rewritten") or stats.get("messages_cached"):
        print(
            "Messages. "
            f"rewritten={stats['messages_rewritten']} "
            f"cached={stats['messages_cached']} "
            f"fallback={stats['messages_fallback']}"
        )
    return 1 if stats["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
