# Packaging Remy

End users: see [docs/install.md](../docs/install.md) — one-line installers
(`install.sh` for Linux/macOS, `install.ps1` for Windows), the self-contained
`~/remy` layout, channels, updates, rollback, repair, and uninstall.

## Native install from source (developers, Linux/macOS)
```sh
cargo build --release
install -m755 target/release/remy ~/.local/bin/remy
remy setup
```

(`packaging/install.sh` remains the minimal dev-build helper; the official
user installer is the root `install.sh`.)

## Debian-style layout
- binary: `/usr/local/bin/remy`
- config: `~/.config/remy/config.toml`
- data: `~/.local/share/remy/remy.sqlite3`
- vault: `~/Documents/Remy Vault/`

## GUI display build
`remy gui` runs the native Iced renderer (`remy-gui`, `display` feature,
iced 0.14 — already wired in `crates/remy-cli/Cargo.toml`). It drives the
same engine, store, approval queue, and providers as `remy chat`: sidebar
chats, transcript, approval popups with exact tool + arguments, settings
page (model, compression, update channel + check). Headless state-machine
tests live in `crates/remy-gui/src/display.rs`. A graphical session is
required at runtime; in headless environments use `remy chat`.

## Browser automation (optional)
Set `[browser] cdp_url` to a Chromium WebSocket debugger URL (launch
Chromium with `--remote-debugging-port=9222` first). Only then are the
gated `browser_*` tools registered; with no endpoint the agent has no
browser tools at all. Every browser action needs approval.
