# Installation

One command, no root access, no compiler needed. Everything lands in
a `remy` directory inside your home directory.

## Commands

Linux / macOS stable:

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh
```

Linux / macOS nightly:

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh -s -- --channel nightly
```

Windows stable (PowerShell 5.1+):

```powershell
Set-ExecutionPolicy Bypass -Scope Process -Force
irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex
```

Windows nightly:

```powershell
$env:REMY_CHANNEL='nightly'
Set-ExecutionPolicy Bypass -Scope Process -Force
irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex
```

Piping into `iex` cannot take arguments, so the channel travels in
`$env:REMY_CHANNEL`. Saving the script first also works:
`powershell -ExecutionPolicy Bypass -File install.ps1 -Channel nightly`.

## Install location

Root defaults to `<home>/remy` (`%USERPROFILE%\remy` on Windows), resolved
from your actual home directory. Override with `--dir DIR` (`-Dir`) or
`REMY_HOME`.

```text
remy/
├── bin/             # remy executable (the only thing updates replace)
├── config/          # config.toml — your settings (persistent)
├── data/            # remy.sqlite3, update-status.json (persistent)
├── memory/          # reserved for separately-stored memory (persistent)
├── plugins/         # installed plugins (persistent)
├── cache/           # rebuildable cache (safe to delete)
├── logs/            # application and update logs
├── updates/         # temporary update staging (safe to delete)
├── backups/         # prior binaries for `remy update rollback`
└── manifest.json    # version, channel, platform, commit/tag metadata
```

Your Obsidian vault stays where it is (`~/Documents/Remy Vault` by
default); the installer never moves it. Configs from a source-checkout
layout (`~/.config/remy`, `~/.local/share/remy`) keep working — the binary
uses the `~/remy` layout only when it runs from inside one.

## Stable vs nightly

- **Stable** (default): highest-semver published, non-prerelease, non-draft
  GitHub release. No valid release or asset → the installer refuses. It
  never silently installs nightly.
- **Nightly**: HEAD commit of the default branch, built from source at that
  exact commit (SHA verified, recorded in `manifest.json`). Requires `git`
  + stable Rust.

Supported: Linux x86_64/ARM64, macOS Apple Silicon/Intel, Windows x86_64.
Windows ARM64 has no published assets — the installer refuses.

## Verification on install

HTTPS to GitHub only, SHA-256 checksum verified, staged binary
health-checked (`--version`) before replacing anything, previous binary
kept and auto-restored on failure.

What that gets you: HTTPS transport, SHA-256 integrity, and releases
built by CI from version tags. The checksum proves the download
arrived complete and untampered — not who built it. Signature
verification doesn’t exist yet, so skim the release notes before
you install.

## Updates, rollback, repair

```sh
remy update check        # check the selected channel now
remy update install      # install the verified update (asks first)
remy update rollback     # restore the newest retained binary
remy update repair       # verify install health (data untouched)
remy update channel stable|nightly
remy doctor              # full diagnostics incl. update line
```

## Uninstall

```sh
sh install.sh --uninstall                 # keeps your data
sh install.sh --uninstall --remove-data   # removes ~/remy entirely
```

Windows: `install.ps1 -Uninstall [-RemoveData]`. Only application files
and added PATH lines are removed. Repair a damaged install with
`remy update repair` or by rerunning the installer.

## Troubleshooting installs

- `remy` not found after install: restart the terminal, or run the PATH
  line the installer printed (`export PATH="$HOME/remy/bin:$PATH"` for
  bash/zsh, `fish_add_path "$HOME/remy/bin"` for fish).
- Unsupported CPU/OS: the installer names what it found and what is
  supported, then exits nonzero — nothing is half-installed.
- macOS/Windows flows are script-tested (syntax, `--check`, target
  mapping); CI builds the native artifacts per OS.
