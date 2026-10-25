# Getting started

## Prerequisites

- **Linux or macOS:** `sh`, `curl`, and `sha256sum` (or `shasum`).
- **Windows:** PowerShell 5.1+ (preinstalled on Windows 10/11). No admin rights.
- **Nightly channel only:** `git` plus a stable Rust toolchain (`cargo`).
- **To chat with a model:** an API key from one supported provider.

## Install

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh
```

Windows (PowerShell):

```powershell
Set-ExecutionPolicy Bypass -Scope Process -Force
irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex
```

This installs into `~/remy` (`%USERPROFILE%\remy`). See
[Installation](installation.md) for channels, verification, and uninstall.

## First-run setup

```sh
export PATH="$HOME/remy/bin:$PATH"
remy setup
```

The setup wizard walks six steps:

1. **Welcome + agent name** — your assistant's own name (default `Remy`).
2. **API type** — OpenAI-compatible (recommended) or Anthropic native.
3. **Provider** — OpenAI, Anthropic, Gemini, Groq, OpenRouter, or a custom endpoint.
4. **Default model** — live discovery when a key is available, date-stamped
   fallback catalog, or a manually entered model ID.
5. **API key** — masked input, optional. Only the environment variable
   *name* is stored; the key itself is never saved by setup.
6. **Review + save** — real connection test, then save.

Rerunning `remy setup` updates provider/model/auth only — vault,
compression, Discord, and other settings are preserved.

Non-interactive (scripts/CI):

```text
remy setup --non-interactive --provider openai --model MODEL_ID
```

Keys never go on the command line — authentication always comes from
the environment. If a required value is missing, setup fails loudly
instead of guessing. See [Configuration](configuration.md).

## Choosing a provider

If you already pay for one AI API, start there. OpenAI-compatible is
the default I’d recommend; pick Anthropic native only if you
specifically want Anthropic’s Messages API. You don’t need the key on
hand — Remy saves your choice and waits until the key’s environment
variable is set.

## Starting the agent

```sh
remy chat        # terminal chat (TUI)
remy gui         # native desktop app
remy doctor      # validate everything: config, providers, store, updates
```

In chat, type `/help` for the 21 slash commands (`/usage`, `/model`,
`/compress`, `/approvals`, ...). Verify your configuration any time with
`remy doctor` — it reports provider, model, data paths, and update status.
