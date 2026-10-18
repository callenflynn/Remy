# Updates — Stable and Nightly channels

Two separate channels with separate version-selection logic.

## Stable (default)

- Source of truth: official, published, **non-prerelease** GitHub Releases
  on version tags (`v1.2.3`). Drafts never appear in the listing; tags that
  look like prereleases (`-beta`, `-rc.1`, `-nightly`, ...) are skipped even
  if the API `prerelease` flag is wrong.
- Selection: highest semver among eligible releases. A newer commit alone
  never advances Stable.
- Install: the release's prebuilt raw binary `remy-<arch>-<os>`
  (e.g. `remy-x86_64-linux`) plus its `.sha256` file. No archives, no
  scripts. The checksum must match before anything touches disk; the staged
  binary must report the expected `--version`; the previous binary is kept
  as backup and restored if the installed binary fails its health check.
- No compatible asset (or no checksum file): install refuses with an
  explanation. Never falls back to a git commit silently.
- Missing from source: `remy update install` on a source checkout still
  installs release binaries (same verification); use the nightly channel
  for commit builds.

## Nightly (opt-in)

- Source of truth: the **latest commit on the upstream default branch**
  (discovered via the repo API, never assumed `main`). Releases are never
  consulted — a newer commit is an update even with no release in sight.
- `remy update check` shows the commit **SHA, date, and message** before
  anything is installed, and labels the result
  `0.1.0-nightly+<sha7>`. Nightly builds may contain regressions or
  incomplete features.
- Installs use CI-built **nightly binary artifacts** when present
  (`nightly.json` on the rolling `nightly` prerelease names the exact
  commit SHA the artifacts were built from; the installer refuses when
  no artifact matches HEAD unless `--allow-stale` is given). From a
  source checkout, `remy update install` instead builds that **exact
  commit from source** (`cargo build --release --bin remy`, the
  documented process in `docs/development.md`):
  dirty trees (modified OR untracked files) abort; fetch, then verify the
  branch tip still equals the checked SHA (remote moved ⇒ re-run check);
  fast-forward only (diverged history refuses, nothing lost); build
  failure restores the previous commit.
- No source checkout (plain binary install): prints the commit plus the
  clone/checkout/build instructions instead of guessing. Official nightly
  binary artifacts are future work — the updater refuses to extract
  archives, so nightly stays source-only until CI ships raw nightly
  binaries with checksums.

## Channel management

```sh
remy version                 # version, channel, commit, install root
remy update channel          # show current channel
remy update channel stable   # switch (installed version untouched)
remy update channel nightly
remy update check            # check selected channel, persist status
remy update install          # install the verified update
remy update install --version v1.2.3   # stable: pin a tag
remy update install --yes    # non-interactive confirm
remy update status           # installed version, channel, latest known
remy update rollback         # restore newest retained binary (reversible)
remy update repair           # verify install health (data untouched)
```

- Switching channels never replaces the installed binary. The transition
  (`upgrade` / `up to date` / `DOWNGRADE`) is shown first; a switch whose
  next install would be a downgrade needs confirmation (`--yes`, or the
  GUI's second-click Confirm switch).
- Installs show whether the update is a **stable release** (tag, date,
  truncated notes) or a **nightly commit** (SHA, date, message) before
  asking. Downgrades and cross-line moves always need confirmation.
- GUI: Settings page shows channel, latest tag/SHA, update state, channel
  buttons, and Check for updates. `remy doctor` prints the same line.
- Automation (`[update]` in config): `auto_check` (default true) refreshes
  the persisted status at most once per 24h on chat/gui startup — check
  only. `auto_install` (default false) additionally installs verified
  stable upgrades in the background (same checksum/health/rollback path).

## Trust model

- Transport: HTTPS to `api.github.com` / `github.com` only.
- Integrity: SHA-256 file shipped with the release must match (proves the
  download is complete and untampered in transit).
- Authenticity: release provenance (tag built in CI by
  `.github/workflows/release.yml`, assets uploaded by that workflow).
  Signature verification (Sigstore/minisign) is future work — review
  release notes before installing.
- Fail closed: missing checksum, mismatch, truncated download, version
  mismatch, failed health check, dirty tree, or moved remote all abort
  with the previous binary/state untouched.

## Recovery

- Stable install failure: the previous binary is restored automatically;
  re-run `remy update status` / `remy doctor` to confirm.
- Replaced binaries are retained in `backups/` (self-contained installs)
  or `<data>/backups` (legacy layout), pruned to the newest 3.
  `remy update rollback` restores the newest one after a `--version`
  health check, keeping the pre-rollback binary too — rollback never
  destroys, it only adds.
- Nightly build failure: the checkout is reset to the previous commit
  (tree was clean, so no work is lost); restart remy — the old binary in
  `target/release` was never replaced.
- `git` checkouts: the updater never runs `reset --hard`/`clean` on your
  behalf except restoring its own just-merged commit after a failed build
  (clean tree, nothing of yours to lose). Dirty trees always abort first.
- Rollback audit: install reports `rolled_back=true/false`; status file
  `~/.local/share/remy/update-status.json` records every check.
