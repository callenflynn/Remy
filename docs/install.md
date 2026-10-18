# Installing Remy

One command, no root, no toolchain. Everything lives in a `remy` directory
inside your home directory.

## One-liners

### Linux — stable

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh
```

### Linux — nightly

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh -s -- --channel nightly
```

### macOS — stable (Apple Silicon and Intel)

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh
```

### macOS — nightly

```bash
curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh -s -- --channel nightly
```

### Windows — stable (PowerShell 5.1+)

```powershell
Set-ExecutionPolicy Bypass -Scope Process -Force
irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex
```

### Windows — nightly

```powershell
$env:REMY_CHANNEL='nightly'
Set-ExecutionPolicy Bypass -Scope Process -Force
irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex
```

(Piping into `iex` cannot take arguments, so the channel travels in
`$env:REMY_CHANNEL`. Saving the script first also works:
`powershell -ExecutionPolicy Bypass -File install.ps1 -Channel nightly`.)

### Trust note on piping into a shell

`curl ... | sh` executes the downloaded script with your user privileges.
What this script does and does not do:

- Only reads/writes inside your home directory. Never asks for root/admin.
- Only downloads from `github.com` over HTTPS (`--proto '=https'` is
  enforced for every download). TLS validation is never disabled.
- Downloads a versioned release artifact, verifies its SHA-256 checksum
  against the published checksum file, health-checks the binary
  (`--version`) — all BEFORE replacing anything — and aborts with the
  previous install untouched on any failure.
- If you prefer not to pipe: download the script, read it, then run it
  (`sh install.sh`), or download the `remy-<target>` binary for your
  platform from the [releases page](https://github.com/callenflynn/Remy/releases)
  and verify the `.sha256` file yourself.

## What gets installed

Root defaults to `<home>/remy` (`%USERPROFILE%\remy` on Windows),
resolved from your actual home directory — never a hardcoded username or
drive. Override with `--dir DIR` (`-Dir` on Windows) or `REMY_HOME`.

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

Notes:

- No global install: nothing goes to `/usr/bin`, `/usr/local`,
  system directories, or system package locations. No Python, Node.js,
  Git, or Rust toolchain is needed to run a released binary.
- Your Obsidian vault stays where it is (`~/Documents/Remy Vault` by
  default); the installer never moves it.
- Already have a config at `~/.config/remy` / data at
  `~/.local/share/remy` (source-checkout layout)? Those keep working:
  the binary uses the `~/remy` layout only when it runs from inside one
  (detected via `manifest.json`, or forced with `REMY_HOME`). Nothing is
  migrated or deleted automatically.
- Rerunning the installer is safe: it repairs missing directories,
  keeps user data, and never duplicates PATH entries.

## Channels

- **Stable** (default): the newest published, non-prerelease, non-draft
  GitHub release on a version tag (`vX.Y.Z`), selected by semver order —
  never by tag-name sorting, never a prerelease/draft/commit. If there is
  no valid stable release or no asset for your platform, the installer
  fails with an explanation. It never silently installs nightly.
- **Nightly**: the HEAD commit of the default branch at install time,
  installed from the CI-built nightly artifact for that exact commit.
  The full SHA is recorded in `manifest.json`. If the latest commit has
  no successful build yet, the installer reports the newest available
  artifact and its SHA and fails — pass `--allow-stale` (`-AllowStale`)
  to install it anyway.

Supported targets: Linux x86_64/ARM64, macOS Apple Silicon/Intel,
Windows x86_64. **Windows ARM64 has no published assets yet** — the
installer refuses instead of fetching the wrong binary.

## Everyday commands

```sh
remy version              # version, channel, commit, install root
remy update status        # installed version, channel, latest known check
remy update check         # check the selected channel now
remy update install       # install the verified update (asks first)
remy update install --yes # non-interactive
remy update --channel stable|nightly   # via: remy update channel stable
remy update rollback      # restore the newest retained binary
remy update repair        # verify install health (user data untouched)
remy doctor               # full diagnostics incl. update line
```

Updates download to a staging area, verify platform, checksum, and the
staged binary's `--version`, back up the running binary, then replace it
(rename-aside on Windows, where a running `.exe` cannot be overwritten).
User configuration, chats, memory, and plugins are never touched. If the
installed binary fails its health check, the previous one is restored
automatically. `remy update rollback` restores the newest backup on
demand (the pre-rollback binary is kept too, so rollback is reversible).
Concurrent updates are not locked across processes — do not run two
`remy update install` at once.

## Uninstall and repair

```sh
sh install.sh --uninstall                 # removes binaries/cache/logs/manifest; KEEPS your data
sh install.sh --uninstall --remove-data   # removes ~/remy entirely
```

(Windows: `install.ps1 -Uninstall [-RemoveData]`.) Uninstall removes only
files this installation created, plus the PATH lines it added. Repair is
`remy update repair`, or just rerun the installer.

## Minimum requirements

- Linux/macOS: `sh`, `curl`, and `sha256sum` or `shasum` (both standard).
- Windows: PowerShell 5.1+ (preinstalled on Windows 10/11; TLS 1.2 is
  enabled by the script). No admin rights.

## Limitations (honest)

- Authenticity rests on GitHub release provenance (tags built and
  uploaded by CI). The checksum proves the download is complete and
  untampered in transit, not who built it. Signature verification
  (Sigstore/minisign) is future work — review release notes before
  installing, and automatic installation stays off unless you enable it.
- macOS and Windows installer flows are script-tested here (syntax and
  `--check`/target mapping) but were not executed on real macOS/Windows
  hosts in this environment; CI builds the native artifacts per OS.
