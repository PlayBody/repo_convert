from __future__ import annotations

from typing import Protocol

from repo_convert.config import Config
from repo_convert.ollama import MessageRewriter, OllamaSettings, RewriteError
from repo_convert.openrouter import OpenRouterMessageRewriter, OpenRouterSettings


OllamaError = RewriteError


class RewriteSettings(Protocol):
    enabled: bool
    rewrite_in_dry_run: bool
    fallback_on_error: bool
    model: str
    cache_file: object


def create_message_rewriter(config: Config) -> MessageRewriter | OpenRouterMessageRewriter | None:
    if config.openrouter and config.openrouter.enabled:
        return OpenRouterMessageRewriter(config.openrouter)
    if config.ollama and config.ollama.enabled:
        return MessageRewriter(config.ollama)
    return None


def active_rewrite_settings(
    config: Config,
) -> OllamaSettings | OpenRouterSettings | None:
    if config.openrouter and config.openrouter.enabled:
        return config.openrouter
    if config.ollama and config.ollama.enabled:
        return config.ollama
    return None


def rewrite_provider_name(config: Config) -> str | None:
    if config.openrouter and config.openrouter.enabled:
        return "openrouter"
    if config.ollama and config.ollama.enabled:
        return "ollama"
    return None
