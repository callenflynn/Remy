# Updates

There are two channels, each with its own way of picking a build.
Switching channels never touches the installed binary, and installs
always tell you what they’re about to do and ask first (unless you
pass `--yes`).

## Everyday commands

```sh
remy version                 # version, channel, commit, install root
remy update status           # installed version, channel, latest known check
remy update check            # check the selected channel now
remy update install          # install the verified update
remy update install --version v1.2.3   # stable: pin a tag
remy update rollback         # restore the newest retained binary
remy update repair           # verify install health (data untouched)
remy update channel stable   # switch channel (binary untouched)
```

## Stable

Stable builds come from published, non-prerelease GitHub releases on
version tags, picking the highest version number among the eligible
ones. Installs use the prebuilt `remy-<arch>-<os>` binary plus its
`.sha256`: checksum match, a staged `--version` check, previous binary
kept, auto-restore if anything fails. If there’s no asset for your
platform, the install refuses — it never quietly falls back to
something else.

## Nightly

Source of truth: latest commit on the upstream default branch. `remy
update check` shows SHA, date, and message first. From a source checkout,
install builds that exact commit (`fetch`, SHA re-verified, fast-forward
only, clean tree required); build failure restores the previous commit.
Plain binary installs print the commit plus build instructions instead of
guessing.

## Automation

`[update]` config: `auto_check` (default true — status refresh at most
once/24h on startup, check only), `auto_install` (default false —
background install of verified stable upgrades through the same
checksum/health/rollback path).

## Recovery

Replaced binaries are retained in `backups/` (newest 3); rollback
restores the newest after a health check and keeps the pre-rollback
binary too — rollback only adds, never destroys. Do not run two
`remy update install` at once (no cross-process lock).
