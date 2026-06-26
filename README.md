## Requirements

- Python 3.10+
- Git
- [Ollama](https://ollama.com) (optional, if `ollama.enabled` is `true`)
- OpenRouter API key (optional, if `openrouter.enabled` is `true`)

## Setup

```bash
cd /root/repo_convert
python3 -m venv .venv
source .venv/bin/activate
```

No `pip install` is required. The project uses the Python standard library only.

## Quick start

```bash
cd /root/repo_convert
source .venv/bin/activate

# 1) Check config
python convert.py config/hertz-to-suranzu.json --status

# 2) Optional: test message rewrite on one line
export OPENROUTER_API_KEY=your-key-here   # if using openrouter
python convert.py config/olric-to-turenou.json --test-rewrite "feat: add middleware support"

# 3) Optional: dry-run first 10 commits
python convert.py config/hertz-to-suranzu.json --dry-run --limit 10

# 4) Full conversion (deletes existing target repo)
python convert.py config/hertz-to-suranzu.json --force
```

## Common commands

| Task | Command |
|------|---------|
| Show config summary | `python convert.py config/hertz-to-suranzu.json --status` |
| Test one commit message rewrite | `python convert.py config/olric-to-turenou.json --test-rewrite "your message"` |
| Dry run (no writes) | `python convert.py config/hertz-to-suranzu.json --dry-run` |
| Dry run first N commits | `python convert.py config/hertz-to-suranzu.json --dry-run --limit 10` |
| Full run from scratch | `python convert.py config/hertz-to-suranzu.json --force` |
| Resume after failure at commit N | `python convert.py config/hertz-to-suranzu.json --start-at N` |

Use `--start-at N` to skip the first `N` commits. Example: if it failed at `[155/568]`, resume with:

```bash
python convert.py config/hertz-to-suranzu.json --start-at 154
```

Do **not** use `--force` when resuming. It keeps the existing target repo.

## Message rewrite setup

Use **either** OpenRouter (recommended on a VPS) **or** local Ollama.

### OpenRouter

```bash
export OPENROUTER_API_KEY=your-key-here
```

Example config block:

```json
"openrouter": {
  "enabled": true,
  "api_key_env": "OPENROUTER_API_KEY",
  "model": "google/gemini-2.5-flash-lite",
  "base_url": "https://openrouter.ai/api/v1",
  "timeout_seconds": 120,
  "cache_file": "../.cache/project-messages.json",
  "fallback_on_error": true
}
```

Default model `google/gemini-2.5-flash-lite` is inexpensive. You can also set `"api_key": "sk-or-..."` directly in config instead of using an env var.

If OpenRouter is slow or fails, the run continues with the replacement-only commit message when `fallback_on_error` is `true`.

### Ollama (local)

Install and warm up the model before a long run:

```bash
ollama pull llama3.2:1b
ollama run llama3.2:1b
```

If Ollama is slow or times out, the run continues using the replacement-only commit message when `fallback_on_error` is `true`.

Restart Ollama if connections keep dropping:

```bash
sudo systemctl restart ollama
```

## Config file

Example: `config/hertz-to-suranzu.json`

| Option | Description |
|--------|-------------|
| `source_repo` | Source Git repo path |
| `target_repo` | Output Git repo path |
| `authors` | List of `{name, email, weight}`; commits assigned by weight ratio |
| `replacements` | Text replacements applied to code and commit messages |
| `exclude_globs` | Paths skipped during conversion |
| `preserve_commit_dates` | Keep original author dates; committer dates match author dates |
| `combine_commits_below_lines` | Merge consecutive small commits until combined diff reaches this line count (0 disables) |
| `rename_paths` | Rename tracked file/directory paths using the same `replacements` rules (default: true) |
| `placeholder_images` | Replace PNG/JPEG/GIF/WebP/BMP/ICO/TIFF files with minimal 1×1 placeholders during conversion (default: false) |
| `tail_commits` | Only convert the last N source commits (skips older history to shrink `.git`) |
| `convert_from` | Start conversion at this source commit hash/prefix instead of the beginning (overrides `tail_commits` when both set) |
| `skip_merge_commits` | Skip merge commits in replay order |
| `remove_comments` | Remove full-line / block comments (keeps functional directives: Go `//go:build`, TS `/// <reference>`, Python `# type:`, etc.) |
| `ollama.enabled` | Enable local Ollama commit message rewrite |
| `ollama.model` | Ollama model name, for example `llama3.2:1b` |
| `openrouter.enabled` | Enable OpenRouter commit message rewrite |
| `openrouter.model` | OpenRouter model id, default `google/gemini-2.5-flash-lite` |
| `openrouter.api_key_env` | Environment variable holding your API key |
| `ollama.fallback_on_error` / `openrouter.fallback_on_error` | Use replacement-only message if rewrite fails |
| `ollama.cache_file` / `openrouter.cache_file` | Cache rewritten messages between runs |

Paths in config are relative to the config file directory.

## Recommended workflow

```bash
source .venv/bin/activate

python convert.py config/hertz-to-suranzu.json --status
python convert.py config/hertz-to-suranzu.json --test-ollama "feat: add routing"
python convert.py config/hertz-to-suranzu.json --dry-run --limit 5
python convert.py config/hertz-to-suranzu.json --force


python convert.py config/olric-to-turenou.json --force

python convert.py config/dkron-to-mippo.json --force

python convert.py config/goyave-to-zarcyuro.json --force


python convert.py config/fantasy-to-alchimia.json --force

```

## Preserved functional directives (`remove_comments: true`)

| Language | Examples kept |
|----------|----------------|
| Go | `//go:build`, `//go:embed`, `// +build`, `//line` |
| JS/TS | `/// <reference ...>`, `//@ts-nocheck`, `// eslint-...` |
| Rust | `// @generated`, `// rustfmt...`, `// clippy::...` |
| Python | `# type:`, `# noqa`, `# pragma:`, `# pylint:`, `# mypy:` |
| Shell | `#!/bin/sh`, `# shellcheck ...` |
| Ruby | `# frozen_string_literal:`, `# encoding:` |
| Kotlin | `// @file:...`, `//region` |
| C/C++ | `// NOLINT...`, `// clang-format...` |
| Lua | `-- luacheck:...` |

Inline comments (`code // note`) are always kept. Re-run with `--force` after changing comment rules.

## After conversion

When a non-dry-run finishes, the tool automatically runs on the target repo:

```bash
git fsck
git gc --prune=now
```

This compacts the repository and helps avoid upload issues when pushing `suranzu` to a remote.

The target repo always uses branch **`main`** (`git init -b main`). Any leftover `master` branch is renamed or removed at the end of conversion.

### Truncated history (`tail_commits` / `convert_from`)

To shrink the uploaded `.git` (old blobs such as vendored assets never enter the target repo), set either:

```json
"tail_commits": 1000
```

or an explicit source commit:

```json
"convert_from": "f06717c4"
```

The tool bootstraps the target tree from the source snapshot **before** the window, then replays only commits from that point to `HEAD`. Silver task `base_commit` values must fall inside the converted window.

During conversion the tool also:

- Sets **committer dates** to match each commit's author date (not the conversion day)
- **Assigns authors** from the `authors` list by weight (e.g. weight 3:1 → ~75% / ~25%)
- **Combines small commits** when individual diffs are below `combine_commits_below_lines`
- **Strips doc-only commit text** (README, `.md`, changelog, LICENSE, examples/, etc.) when those paths are in `exclude_globs`
- **Renames paths** (files and directories) when replacement keywords appear in their names — e.g. `olric.go` → `turenou.go`, `cmd/olric-server/` → `cmd/turenou-server/`





cd /root/repo_convert/repos
zip -r gacciza-submission.zip gacciza

zip -r turenou-submission.zip turenou

zip -r mippo-submission.zip mippo

zip -r zarcyuro-submission.zip zarcyuro

zip -r usarah-submission.zip usarah