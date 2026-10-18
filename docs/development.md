# Development

```sh
cargo fmt --all
cargo clippy --workspace --all-targets -- -D warnings
cargo test --workspace
cargo build --release
./target/release/remy doctor
```

Measure (release): `/usr/bin/time -v ./target/release/remy doctor`,
idle TUI RSS via `ps -o rss`, CPU via `top`. Record in the release notes —
never claim unverified numbers.

GUI display build: add `iced` renderer in `packaging/` per architecture notes;
`remy-gui` state machine is renderer-agnostic and headless-testable.

## Measured (release build, 2026-10-18, Arch Linux x86_64)

- `cargo test --workspace`: 72 passed, 0 failed (exit 0).
- `cargo clippy --workspace --all-targets -- -D warnings`: clean.
- `cargo fmt --all -- --check`: clean.
- Binary: `target/release/remy` ~13.3 MB.
- Startup (`remy doctor`): ~0.01 s.
- Idle TUI (`remy chat` blocked on stdin): RSS ~10.5 MB, CPU 0.0% over 6 s
  (targets: <150 MB RAM, <1% CPU — met with large margin).
- Vault: 300-note index + FTS search ~0.13 s; 2000-note index + search ~0.82 s
  (incremental re-index skips unchanged files by mtime+hash).
- Long sessions: in-memory history capped at 20,000 messages
  (pending/system never dropped); SQLite is the durable record.
- Live-inference, Discord round-trip, live Chromium, and MCP against real
  servers were NOT measured here (no API keys/services in this environment);
  streaming, routing, fallback, and approval gating are covered by mock-server
  and adversarial tests + `remy doctor`.
