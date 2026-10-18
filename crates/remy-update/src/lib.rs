//! remy-update: GitHub-based updates for Remy. Checks the official Releases
//! API, validates assets, installs atomically with rollback. Never executes
//! anything fetched from the network: the only thing ever run is the
//! downloaded binary itself, and only AFTER checksum verification, and only
//! as `new-binary --version` for the health check.
//!
//! Trust model (documented honestly):
//! - Transport: HTTPS to api.github.com / github.com only.
//! - Integrity: SHA-256 checksum file published alongside the asset must
//!   match. A checksum from the same host proves the download is complete
//!   and untampered in transit — it is NOT authenticity proof against a
//!   compromised release itself.
//! - Authenticity: GitHub release provenance (tag signed in CI, assets
//!   uploaded by the release workflow). Signature verification (Sigstore /
//!   minisign) is release-process future work, tracked in
//!   docs/TRACEABILITY.md. Until then: review release notes before
//!   installing, and automatic installation stays OFF unless explicitly
//!   enabled.
//! - Fail closed: missing checksum, truncated download, version mismatch,
//!   failed health check, or dirty source tree all abort with the previous
//!   binary/state untouched.

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::time::Duration;

pub mod home;

pub const DEFAULT_API_BASE: &str = "https://api.github.com";
pub const DEFAULT_REPO: &str = "callenflynn/Remy";
/// Refuse downloads larger than this (release binaries are ~15 MB).
pub const MAX_ASSET_BYTES: u64 = 100 * 1024 * 1024;

/// Update channel. The two channels use SEPARATE version-selection logic:
/// Stable advances only on published version-tagged releases; Nightly
/// tracks the default branch HEAD commit and never consults releases.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Channel {
    Stable,
    Nightly,
}

impl Channel {
    pub fn as_str(self) -> &'static str {
        match self {
            Channel::Stable => "stable",
            Channel::Nightly => "nightly",
        }
    }
    pub fn parse(s: &str) -> Result<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "stable" => Ok(Channel::Stable),
            "nightly" => Ok(Channel::Nightly),
            other => anyhow::bail!("unknown channel {other:?}; expected stable|nightly"),
        }
    }
}

/// Commit SHA baked in at build time (release workflow sets REMY_COMMIT_SHA).
/// `"unknown"` for local builds — nightly treats them as behind HEAD.
pub fn build_commit_sha() -> String {
    option_env!("REMY_COMMIT_SHA")
        .unwrap_or("unknown")
        .to_string()
}

/// `0.1.0-nightly+<sha7>` style label for nightly installs.
pub fn nightly_label(base: &semver::Version, sha: &str) -> String {
    let short = sha.chars().take(7).collect::<String>();
    format!("{}-nightly+{short}", base_major_minor_patch(base))
}

fn base_major_minor_patch(v: &semver::Version) -> String {
    format!("{}.{}.{}", v.major, v.minor, v.patch)
}

/// How a proposed install compares to what's running. Compares BASE
/// versions (major.minor.patch), so a `0.2.0-nightly+abc` install is
/// correctly seen as NEWER than stable `0.1.0` and a stable `0.1.0`
/// install over it as a DOWNGRADE. Same base with current prerelease +
/// target release counts as Upgrade (joining the release line).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Transition {
    UpToDate,
    Upgrade,
    Downgrade,
}

pub fn base_transition(current: &semver::Version, target: &semver::Version) -> Transition {
    let c = (current.major, current.minor, current.patch);
    let t = (target.major, target.minor, target.patch);
    if t == c {
        if current.pre.is_empty() && target.pre.is_empty() {
            Transition::UpToDate
        } else if current.pre.is_empty() {
            Transition::Downgrade // release installed, target is prerelease of same base
        } else if target.pre.is_empty() {
            Transition::Upgrade // nightly/prerelease -> same-base release
        } else {
            Transition::UpToDate // same base prereleases: not comparable, no move
        }
    } else if t > c {
        Transition::Upgrade
    } else {
        Transition::Downgrade
    }
}

/// Tags that look like pre-releases are excluded from Stable even when the
/// API `prerelease` flag is false (belt and braces: `nightly`, `alpha`,
/// `beta`, `rc`, `preview`, `dev` markers, or any semver prerelease part).
/// Stable tags are `vX.Y.Z` / `X.Y.Z` exactly.
pub fn is_stable_tag(tag: &str) -> bool {
    let t = tag.strip_prefix('v').unwrap_or(tag);
    match t.parse::<semver::Version>() {
        Ok(v) => v.pre.is_empty(),
        Err(_) => false,
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateConfig {
    pub repo: String,
    pub channel: Channel,
    pub auto_check: bool,
    pub auto_install: bool,
}

impl Default for UpdateConfig {
    fn default() -> Self {
        Self {
            repo: DEFAULT_REPO.into(),
            channel: Channel::Stable,
            auto_check: true,
            auto_install: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReleaseAsset {
    pub name: String,
    pub download_url: String,
    pub size: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Release {
    pub tag: String,
    pub version: semver::Version,
    pub name: String,
    pub published_at: String,
    pub notes: String,
    pub prerelease: bool,
    pub assets: Vec<ReleaseAsset>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckResult {
    pub current: String,
    pub latest: Option<Release>,
    pub update_available: bool,
}

/// Persisted update state, read by `remy doctor`, `remy update status`,
/// and the GUI settings page.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateStatus {
    pub current: String,
    pub channel: Channel,
    pub latest_tag: Option<String>,
    /// HEAD commit SHA when the last check ran on the nightly channel.
    #[serde(default)]
    pub latest_sha: Option<String>,
    pub update_available: bool,
    pub last_check: String,
    pub last_result: String,
}

pub fn status_path(data_dir: &std::path::Path) -> std::path::PathBuf {
    data_dir.join("update-status.json")
}

pub fn write_status(path: &std::path::Path, st: &UpdateStatus) -> Result<()> {
    if let Some(p) = path.parent() {
        std::fs::create_dir_all(p)?;
    }
    std::fs::write(path, serde_json::to_string_pretty(st)?)?;
    Ok(())
}

pub fn read_status(path: &std::path::Path) -> Option<UpdateStatus> {
    std::fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
}

/// `x86_64-linux` style target of THIS binary, mapped from std consts.
pub fn current_target() -> String {
    let arch = std::env::consts::ARCH;
    let os = std::env::consts::OS;
    format!("{arch}-{os}")
}

fn client() -> Result<reqwest::Client> {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(30))
        .user_agent("remy-updater")
        .build()
        .context("http client")
}

/// Check the Releases API. Uses the official API (never HTML scraping),
/// honors rate limits (429/403 surface as explicit errors, never as
/// "up to date"), and works offline by failing — not by guessing.
pub async fn check(
    api_base: &str,
    repo: &str,
    channel: Channel,
    current: &semver::Version,
) -> Result<CheckResult> {
    let url = format!(
        "{}/repos/{repo}/releases?per_page=20",
        api_base.trim_end_matches('/')
    );
    let resp = client()?
        .get(&url)
        .header("Accept", "application/vnd.github+json")
        .send()
        .await
        .context("contact github releases api")?;
    let status = resp.status();
    if status == reqwest::StatusCode::FORBIDDEN || status == reqwest::StatusCode::TOO_MANY_REQUESTS
    {
        anyhow::bail!("github api rate limited (HTTP {status}); retry later — NOT up to date");
    }
    if !status.is_success() {
        let body: String = resp
            .text()
            .await
            .unwrap_or_default()
            .chars()
            .take(300)
            .collect();
        anyhow::bail!("github releases api: HTTP {status} {body}");
    }
    let list: Vec<serde_json::Value> = resp.json().await.context("decode releases")?;
    let mut best: Option<Release> = None;
    for v in &list {
        // Stable NEVER advances on prereleases: API flag OR tag shape.
        // Drafts never appear in this listing; non-semver tags are ignored.
        if channel == Channel::Stable && v["prerelease"].as_bool().unwrap_or(false) {
            continue;
        }
        let tag = v["tag_name"].as_str().unwrap_or("").trim().to_string();
        if channel == Channel::Stable && !is_stable_tag(&tag) {
            continue;
        }
        let ver: semver::Version = match tag.strip_prefix('v').unwrap_or(&tag).parse() {
            Ok(v) => v,
            Err(_) => continue, // non-semver tags are ignored, not fatal
        };
        // Nightly MUST NOT be limited to published tags: it ignores this
        // endpoint entirely (see nightly::check). A Nightly check calling
        // here is a programming error.
        if channel == Channel::Nightly {
            anyhow::bail!("nightly channel must use nightly::check (commit API), not releases");
        }
        let rel = Release {
            tag: tag.clone(),
            version: ver,
            name: v["name"].as_str().unwrap_or(&tag).to_string(),
            published_at: v["published_at"].as_str().unwrap_or("").to_string(),
            notes: v["body"].as_str().unwrap_or("").to_string(),
            prerelease: v["prerelease"].as_bool().unwrap_or(false),
            assets: v["assets"]
                .as_array()
                .cloned()
                .unwrap_or_default()
                .iter()
                .map(|a| ReleaseAsset {
                    name: a["name"].as_str().unwrap_or("").to_string(),
                    download_url: a["browser_download_url"].as_str().unwrap_or("").to_string(),
                    size: a["size"].as_u64().unwrap_or(u64::MAX),
                })
                .collect(),
        };
        if best
            .as_ref()
            .map(|b: &Release| rel.version > b.version)
            .unwrap_or(true)
        {
            best = Some(rel);
        }
    }
    let update_available = best.as_ref().map(|b| b.version > *current).unwrap_or(false);
    Ok(CheckResult {
        current: current.to_string(),
        latest: best,
        update_available,
    })
}

/// Fetch one tagged release (for `install --version X`). Channel rules
/// still apply: stable refuses prerelease/non-stable tags.
pub async fn find_tagged_release(
    api_base: &str,
    repo: &str,
    channel: Channel,
    tag: &str,
) -> Result<Release> {
    let want = tag.trim();
    let url = format!(
        "{}/repos/{repo}/releases?per_page=100",
        api_base.trim_end_matches('/')
    );
    let resp = client()?
        .get(&url)
        .header("Accept", "application/vnd.github+json")
        .send()
        .await
        .context("contact github releases api")?;
    let status = resp.status();
    if status == reqwest::StatusCode::FORBIDDEN || status == reqwest::StatusCode::TOO_MANY_REQUESTS
    {
        anyhow::bail!("github api rate limited (HTTP {status}); retry later");
    }
    if !status.is_success() {
        anyhow::bail!("github releases api: HTTP {status}");
    }
    let list: Vec<serde_json::Value> = resp.json().await.context("decode releases")?;
    for v in &list {
        let t = v["tag_name"].as_str().unwrap_or("").trim();
        if t != want && t.strip_prefix('v').unwrap_or(t) != want.strip_prefix('v').unwrap_or(want) {
            continue;
        }
        let pre = v["prerelease"].as_bool().unwrap_or(false);
        if channel == Channel::Stable && (pre || !is_stable_tag(t)) {
            anyhow::bail!("release {t} is not a stable release; refusing on the stable channel");
        }
        let ver: semver::Version = t
            .strip_prefix('v')
            .unwrap_or(t)
            .parse()
            .context("tag not semver")?;
        return Ok(Release {
            tag: t.to_string(),
            version: ver,
            name: v["name"].as_str().unwrap_or(t).to_string(),
            published_at: v["published_at"].as_str().unwrap_or("").to_string(),
            notes: v["body"].as_str().unwrap_or("").to_string(),
            prerelease: pre,
            assets: v["assets"]
                .as_array()
                .cloned()
                .unwrap_or_default()
                .iter()
                .map(|a| ReleaseAsset {
                    name: a["name"].as_str().unwrap_or("").to_string(),
                    download_url: a["browser_download_url"].as_str().unwrap_or("").to_string(),
                    size: a["size"].as_u64().unwrap_or(u64::MAX),
                })
                .collect(),
        });
    }
    anyhow::bail!("no release tagged {want}")
}

/// Download bytes with a hard size cap. A Content-Length lie (truncation)
/// fails here because the checksum step afterwards cannot match.
async fn download_capped(url: &str, limit: u64) -> Result<Vec<u8>> {
    let resp = client()?.get(url).send().await.context("download asset")?;
    if !resp.status().is_success() {
        anyhow::bail!("asset download: HTTP {}", resp.status());
    }
    if let Some(len) = resp.content_length() {
        if len > limit {
            anyhow::bail!("asset too large ({len} > {limit})");
        }
    }
    let bytes = resp.bytes().await.context("read asset")?;
    if bytes.len() as u64 > limit {
        anyhow::bail!("asset too large ({} > {limit})", bytes.len());
    }
    Ok(bytes.to_vec())
}

fn sha256_hex(bytes: &[u8]) -> String {
    use sha2::Digest;
    hex_of(&sha2::Sha256::digest(bytes))
}

fn hex_of(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push_str(&format!("{b:02x}"));
    }
    s
}

/// Parse a `.sha256` checksum file: `<hex>  <filename>` (or bare hex).
fn parse_checksum_file(text: &str, asset_name: &str) -> Result<String> {
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }
        let mut parts = line.split_whitespace();
        let sum = parts.next().unwrap_or("");
        let file = parts.next().unwrap_or("").trim_start_matches('*');
        if (file.is_empty() || file == asset_name || text.trim().len() == sum.len())
            && sum.len() == 64
            && sum.chars().all(|c| c.is_ascii_hexdigit())
        {
            return Ok(sum.to_lowercase());
        }
    }
    anyhow::bail!("no valid sha256 for {asset_name} in checksum file")
}

// NOTE: raw binaries only — no archives. Extracting tar/sh/zip with
// system tools (or new archive parsers) on untrusted input is exactly the
// attack surface this updater refuses. The release workflow ships
// `remy-<target>` + `remy-<target>.sha256` and nothing else.

/// Install a release into `dest_exe` (full path of the `remy` binary).
/// Raw-binary assets only (`remy-<target>` + `.sha256`): no archives, no
/// scripts, nothing executed before verification. The replaced binary is
/// discarded on success (transient backup beside the destination).
/// For rollback support, use [`install_release_keep_backup`] with the
/// installation's `backups/` directory instead.
pub async fn install_release(
    release: &Release,
    dest_exe: &std::path::Path,
    expected_version: &semver::Version,
) -> Result<InstallReport> {
    install_release_to(release, dest_exe, expected_version, None).await
}

/// Like [`install_release`], but the replaced binary is retained in
/// `backups_dir` (pruned to [`home::KEEP_BACKUPS`]) so that
/// `remy update rollback` can restore it. Uses the Windows-safe replace
/// path ([`home::replace_binary`]): on Windows the running binary is
/// renamed aside first (permitted) instead of overwritten (refused).
pub async fn install_release_keep_backup(
    release: &Release,
    dest_exe: &std::path::Path,
    expected_version: &semver::Version,
    backups_dir: &std::path::Path,
) -> Result<InstallReport> {
    install_release_to(release, dest_exe, expected_version, Some(backups_dir)).await
}

async fn install_release_to(
    release: &Release,
    dest_exe: &std::path::Path,
    expected_version: &semver::Version,
    backups_dir: Option<&std::path::Path>,
) -> Result<InstallReport> {
    if release.version != *expected_version {
        anyhow::bail!("release {} != expected {expected_version}", release.tag);
    }
    let (asset_name, sum_name) = raw_asset_names();
    let asset = release
        .assets
        .iter()
        .find(|a| a.name == asset_name)
        .ok_or_else(|| {
            anyhow::anyhow!(
                "release {} has no asset {asset_name} (target {})",
                release.tag,
                current_target()
            )
        })?;
    if asset.size > MAX_ASSET_BYTES {
        anyhow::bail!("asset too large: {}", asset.size);
    }
    // Production requires HTTPS. Tests run a local HTTP mock and opt in
    // explicitly via env — never by configuration.
    let insecure = std::env::var("REMY_UPDATE_INSECURE_HTTP").as_deref() == Ok("1");
    if asset.download_url.is_empty()
        || (!asset.download_url.starts_with("https://")
            && !(insecure && asset.download_url.starts_with("http://127.0.0.1")))
    {
        anyhow::bail!("asset has no https download url");
    }
    let sum_asset = release
        .assets
        .iter()
        .find(|a| a.name == sum_name)
        .ok_or_else(|| anyhow::anyhow!("release has no checksum file {sum_name}; refusing to install without integrity proof"))?;
    // 1. Download to memory (bounded), then verify BEFORE touching disk.
    let bytes = download_capped(&asset.download_url, MAX_ASSET_BYTES).await?;
    let sum_text = download_capped(&sum_asset.download_url, 64 * 1024).await?;
    let sum_text = String::from_utf8(sum_text).context("checksum file not utf-8")?;
    let expected = parse_checksum_file(&sum_text, &asset_name)?;
    let actual = sha256_hex(&bytes);
    if actual != expected {
        anyhow::bail!(
            "checksum mismatch for {asset_name}: download is corrupt or tampered; refusing install"
        );
    }
    // 2. Stage beside the destination (same filesystem => atomic rename).
    let parent = dest_exe
        .parent()
        .ok_or_else(|| anyhow::anyhow!("no parent dir"))?;
    let staged = parent.join(format!(
        ".remy-update-{}",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_millis()
    ));
    std::fs::write(&staged, &bytes).context("stage update")?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::set_permissions(&staged, std::fs::Permissions::from_mode(0o755))?;
    }
    // 3. Health check the STAGED binary before it replaces anything.
    check_binary_version(&staged, expected_version)?;
    // 4. Preserve the running binary, then atomic replace.
    // 4. Preserve the running binary, then atomic replace.
    // With a backups dir: persistent backup for `remy update rollback`
    // (Windows-safe: rename-aside, never overwrite-in-place).
    // Without: transient backup beside the destination, removed on success.
    let had_previous = dest_exe.exists();
    let backup: std::path::PathBuf = match backups_dir {
        Some(dir) => home::replace_binary(dest_exe, &staged, dir)?,
        None => {
            let backup = parent.join(format!(
                ".remy-backup-{}",
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_millis()
            ));
            let had_previous = dest_exe.exists();
            if had_previous {
                std::fs::copy(dest_exe, &backup).context("back up current binary")?;
            }
            match std::fs::rename(&staged, dest_exe) {
                Ok(()) => {}
                Err(e) => {
                    // Locked/permission: restore nothing (nothing changed).
                    let _ = std::fs::remove_file(&staged);
                    anyhow::bail!(
                        "cannot replace {} ({e}); update staged nowhere — no files changed",
                        dest_exe.display()
                    );
                }
            }
            backup
        }
    };
    // 5. Verify the installed binary, roll back on failure.
    match check_binary_version(dest_exe, expected_version) {
        Ok(()) => {
            if backups_dir.is_none() {
                let _ = std::fs::remove_file(&backup);
            }
            let _ = std::fs::remove_file(&staged);
            Ok(InstallReport {
                installed_version: release.version.to_string(),
                dest: dest_exe.to_path_buf(),
                rolled_back: false,
            })
        }
        Err(e) => {
            if had_previous && backup.exists() {
                if cfg!(windows) {
                    let _ = std::fs::remove_file(dest_exe);
                    let _ = std::fs::rename(&backup, dest_exe);
                } else {
                    let _ = std::fs::copy(&backup, dest_exe);
                }
            }
            let _ = std::fs::remove_file(&staged);
            anyhow::bail!(
                "installed binary failed health check ({e:#}); rolled back to previous version"
            );
        }
    }
}

/// Raw-binary asset naming: `remy-<target>` (+`.sha256`), with `.exe` on
/// Windows (CreateProcess needs the extension). No archives.
pub fn raw_asset_names() -> (String, String) {
    let mut base = format!("remy-{}", current_target());
    if cfg!(windows) {
        base.push_str(".exe");
    }
    let sum = format!("{base}.sha256");
    (base, sum)
}

fn check_binary_version(bin: &std::path::Path, expected: &semver::Version) -> Result<()> {
    let out = std::process::Command::new(bin)
        .arg("--version")
        .output()
        .context("run staged binary --version")?;
    if !out.status.success() {
        anyhow::bail!("binary --version exited {}", out.status);
    }
    let text = String::from_utf8_lossy(&out.stdout).to_string();
    if !text.contains(&expected.to_string()) {
        anyhow::bail!("binary reports {text:?}, expected version {expected}");
    }
    Ok(())
}

#[derive(Debug, Clone)]
pub struct InstallReport {
    pub installed_version: String,
    pub dest: std::path::PathBuf,
    pub rolled_back: bool,
}

/// Source-checkout updates (developers running from git).
pub mod source {
    use super::*;

    /// Inspect the checkout: branch, target commit, dirtiness. Never changes anything.
    pub fn inspect(repo_dir: &std::path::Path, target: &str) -> Result<SourcePlan> {
        let git = |args: &[&str]| -> Result<String> {
            let out = std::process::Command::new("git")
                .args(args)
                .current_dir(repo_dir)
                .output()
                .context("run git")?;
            if !out.status.success() {
                anyhow::bail!(
                    "git {} failed: {}",
                    args.join(" "),
                    String::from_utf8_lossy(&out.stderr)
                );
            }
            Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
        };
        let branch = git(&["rev-parse", "--abbrev-ref", "HEAD"])?;
        let current = git(&["rev-parse", "HEAD"])?;
        let porcelain = git(&["status", "--porcelain"])?;
        if !porcelain.trim().is_empty() {
            anyhow::bail!("working tree is dirty; commit or stash your work first — the updater never discards local changes");
        }
        // Fetch only (read-only network op, changes nothing local).
        git(&["fetch", "origin"])?;
        let target_commit = git(&["rev-parse", target])?;
        Ok(SourcePlan {
            branch,
            current,
            target: target.to_string(),
            target_commit,
        })
    }

    #[derive(Debug, Clone)]
    pub struct SourcePlan {
        pub branch: String,
        pub current: String,
        pub target: String,
        pub target_commit: String,
    }

    /// Apply the plan: fast-forward ONLY (never merge commits, never reset
    /// with local changes — inspect() already refused dirt), then build.
    /// On build failure the previous commit is restored. Newly fetched
    /// build scripts are untrusted code: this function builds them only
    /// after explicit user confirmation upstream (CLI prompts).
    pub fn apply(plan: &SourcePlan, repo_dir: &std::path::Path) -> Result<()> {
        let git = |args: &[&str]| -> Result<String> {
            let out = std::process::Command::new("git")
                .args(args)
                .current_dir(repo_dir)
                .output()
                .context("run git")?;
            if !out.status.success() {
                anyhow::bail!(
                    "git {} failed: {}",
                    args.join(" "),
                    String::from_utf8_lossy(&out.stderr)
                );
            }
            Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
        };
        if plan.current == plan.target_commit {
            return Ok(());
        }
        // Fast-forward only: refuses when history diverged (no data loss).
        git(&["merge", "--ff-only", &plan.target_commit])?;
        let build = std::process::Command::new("cargo")
            .args(["build", "--release", "--bin", "remy"])
            .current_dir(repo_dir)
            .output()
            .context("run cargo build")?;
        if !build.status.success() {
            // Restore the previous commit (tree was clean; the merge is the
            // only change, so this loses no user work).
            let _ = git(&["reset", "--hard", &plan.current]);
            anyhow::bail!(
                "build of {} failed; restored {}",
                plan.target_commit,
                plan.current
            );
        }
        Ok(())
    }
}

/// Nightly channel: tracks the default-branch HEAD commit via the Commits
/// API. Releases (stable or otherwise) are NEVER consulted here — a newer
/// commit means an update even when no release exists, and a newer
/// release never matters. Installs build that EXACT commit from source
/// (pinned SHA, verified after fetch); raw-binary nightly artifacts are
/// release-process future work (see docs/TRACEABILITY.md) because the
/// updater refuses to extract archives.
pub mod nightly {
    use super::*;

    #[derive(Debug, Clone, Serialize, Deserialize)]
    pub struct NightlyCommit {
        pub sha: String,
        pub date: String,
        pub message: String,
        pub branch: String,
    }

    impl NightlyCommit {
        pub fn short_sha(&self) -> String {
            self.sha.chars().take(7).collect()
        }
        /// One-line display shown BEFORE installation (spec: SHA, date,
        /// message).
        pub fn display(&self) -> String {
            let first = self.message.lines().next().unwrap_or("");
            format!(
                "nightly {} ({}) {} — {first}",
                self.short_sha(),
                self.date,
                self.branch
            )
        }
    }

    #[derive(Debug, Clone)]
    pub struct NightlyCheck {
        /// What's installed: version, `*-nightly+<sha>`, or `"unknown"`.
        pub current_label: String,
        pub commit: NightlyCommit,
        /// True when HEAD != the installed commit. Stable-versioned
        /// installs are a different lineage: always "available" (a
        /// cross-line move that needs explicit confirmation).
        pub update_available: bool,
    }

    /// HEAD commit of the repo's default branch. `current_label` is the
    /// installed version string (may be `"unknown"`).
    pub async fn check(api_base: &str, repo: &str, current_label: &str) -> Result<NightlyCheck> {
        let base = api_base.trim_end_matches('/');
        let c = client()?;
        // 1. Default branch (never assume `main`/`master`).
        let repo_url = format!("{base}/repos/{repo}");
        let resp = c
            .get(&repo_url)
            .header("Accept", "application/vnd.github+json")
            .send()
            .await
            .context("contact github repo api")?;
        let status = resp.status();
        if status == reqwest::StatusCode::FORBIDDEN
            || status == reqwest::StatusCode::TOO_MANY_REQUESTS
        {
            anyhow::bail!("github api rate limited (HTTP {status}); retry later — NOT up to date");
        }
        if !status.is_success() {
            anyhow::bail!("github repo api: HTTP {status}");
        }
        let meta: serde_json::Value = resp.json().await.context("decode repo")?;
        let branch = meta["default_branch"]
            .as_str()
            .unwrap_or("main")
            .to_string();
        // 2. Newest commit on that branch.
        let commits_url = format!("{base}/repos/{repo}/commits?sha={branch}&per_page=1");
        let resp = c
            .get(&commits_url)
            .header("Accept", "application/vnd.github+json")
            .send()
            .await
            .context("contact github commits api")?;
        let status = resp.status();
        if status == reqwest::StatusCode::FORBIDDEN
            || status == reqwest::StatusCode::TOO_MANY_REQUESTS
        {
            anyhow::bail!("github api rate limited (HTTP {status}); retry later — NOT up to date");
        }
        if !status.is_success() {
            anyhow::bail!("github commits api: HTTP {status}");
        }
        let list: Vec<serde_json::Value> = resp.json().await.context("decode commits")?;
        let top = list
            .into_iter()
            .next()
            .ok_or_else(|| anyhow::anyhow!("no commits on branch {branch}"))?;
        let sha = top["sha"].as_str().unwrap_or("").to_string();
        if sha.is_empty() {
            anyhow::bail!("commit without sha");
        }
        let commit = NightlyCommit {
            sha,
            date: top["commit"]["committer"]["date"]
                .as_str()
                .or_else(|| top["commit"]["author"]["date"].as_str())
                .unwrap_or("")
                .to_string(),
            message: top["commit"]["message"].as_str().unwrap_or("").to_string(),
            branch,
        };
        // Installed == HEAD (by embedded SHA) => up to date. Anything
        // else (stable version, unknown local build, older SHA) => behind.
        let update_available =
            !current_label.contains(&commit.sha) && !current_label.contains(&commit.short_sha());
        Ok(NightlyCheck {
            current_label: current_label.to_string(),
            commit,
            update_available,
        })
    }

    /// Install the checked commit from a source checkout: refuse dirty
    /// trees (modified AND untracked), fetch, verify the branch tip is
    /// still EXACTLY the checked SHA (remote moved => re-run check),
    /// fast-forward only, build, roll back on build failure. Returns the
    /// new label. Non-checkouts get instructions, never a surprise.
    pub fn install_commit(
        repo_dir: &std::path::Path,
        commit: &NightlyCommit,
        base_version: &semver::Version,
    ) -> Result<String> {
        let git = |args: &[&str]| -> Result<String> {
            let out = std::process::Command::new("git")
                .args(args)
                .current_dir(repo_dir)
                .output()
                .context("run git")?;
            if !out.status.success() {
                anyhow::bail!(
                    "git {} failed: {}",
                    args.join(" "),
                    String::from_utf8_lossy(&out.stderr)
                );
            }
            Ok(String::from_utf8_lossy(&out.stdout).trim().to_string())
        };
        let porcelain = git(&["status", "--porcelain"])?;
        if !porcelain.trim().is_empty() {
            anyhow::bail!("working tree is dirty (modified or untracked files present); commit or stash first — the updater never discards local changes");
        }
        git(&["fetch", "origin", &commit.branch])?;
        let tip = git(&["rev-parse", &format!("origin/{}", commit.branch)])?;
        if tip != commit.sha {
            anyhow::bail!(
                "remote {} moved ({} != checked {}); re-run `remy update check`",
                commit.branch,
                &tip[..7.min(tip.len())],
                commit.short_sha()
            );
        }
        let current = git(&["rev-parse", "HEAD"])?;
        if current != commit.sha {
            // Fast-forward only: refuses when history diverged (no loss).
            git(&["merge", "--ff-only", &commit.sha])?;
        }
        let build = std::process::Command::new("cargo")
            .args(["build", "--release", "--bin", "remy"])
            .current_dir(repo_dir)
            .output()
            .context("run cargo build")?;
        if !build.status.success() {
            if current != commit.sha {
                let _ = git(&["reset", "--hard", &current]);
            }
            anyhow::bail!(
                "build of {} failed; restored {}",
                commit.short_sha(),
                &current[..7.min(current.len())]
            );
        }
        Ok(nightly_label(base_version, &commit.sha))
    }

    /// Guidance for binary installs with no source checkout (documented
    /// source-build process; nightly binary artifacts are future work).
    pub fn source_build_instructions(commit: &NightlyCommit, repo: &str) -> String {
        format!(
            "no source checkout: to install {} clone https://github.com/{repo}, `git checkout {}`, then `cargo build --release --bin remy` (documented in docs/development.md)",
            commit.display(),
            commit.sha
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};

    fn ver(s: &str) -> semver::Version {
        s.parse().unwrap()
    }

    /// Mock GitHub API + asset server (raw TCP HTTP): serves /releases and any
    /// programmed asset bytes. Records requests for assertions.
    type AssetMap = Arc<Mutex<std::collections::HashMap<String, (u16, Vec<u8>)>>>;
    type RouteList = Arc<Mutex<Vec<(String, u16, Vec<u8>)>>>;
    type ReleaseSpec<'a> = (&'a str, bool, Vec<(&'a str, &'a str)>);

    struct MockHub {
        base: String,
        assets: AssetMap,
        /// Ordered substring routes, checked BEFORE /releases and assets.
        routes: RouteList,
    }

    impl MockHub {
        async fn start(releases_body: &str, releases_status: u16) -> Self {
            use tokio::io::{AsyncReadExt, AsyncWriteExt};
            let assets: AssetMap = Arc::new(Mutex::new(std::collections::HashMap::new()));
            let assets_srv = assets.clone();
            let routes: RouteList = Arc::new(Mutex::new(vec![]));
            let routes_srv = routes.clone();
            let body = releases_body.to_string();
            let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr = listener.local_addr().unwrap();
            tokio::spawn(async move {
                loop {
                    let (mut sock, _) = match listener.accept().await {
                        Ok(s) => s,
                        Err(_) => break,
                    };
                    let mut buf = vec![0u8; 65536];
                    let n = sock.read(&mut buf).await.unwrap_or(0);
                    let req = String::from_utf8_lossy(&buf[..n]).to_string();
                    let path = req
                        .lines()
                        .next()
                        .unwrap_or("")
                        .split_whitespace()
                        .nth(1)
                        .unwrap_or("")
                        .to_string();
                    let routed: Option<(u16, Vec<u8>)> = routes_srv
                        .lock()
                        .unwrap()
                        .iter()
                        .find(|(sub, _, _)| path.contains(sub.as_str()))
                        .map(|(_, s, b)| (*s, b.clone()));
                    let (status, payload): (u16, Vec<u8>) = if let Some(r) = routed {
                        r
                    } else if path.contains("/releases") {
                        (releases_status, body.clone().into_bytes())
                    } else if let Some(a) = assets_srv.lock().unwrap().get(&path) {
                        a.clone()
                    } else {
                        (404, b"nope".to_vec())
                    };
                    let reason = match status {
                        200 => "OK",
                        404 => "Not Found",
                        429 => "Too Many Requests",
                        _ => "Error",
                    };
                    let head = format!(
                    "HTTP/1.1 {status} {reason}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    payload.len()
                );
                    if sock.write_all(head.as_bytes()).await.is_err() {
                        break;
                    }
                    if sock.write_all(&payload).await.is_err() {
                        break;
                    }
                }
            });
            Self {
                base: format!("http://{addr}"),
                assets,
                routes,
            }
        }

        /// Serve `body` for any request path containing `substr` (first match
        /// wins — register more specific paths first).
        fn route(&self, substr: &str, status: u16, body: Vec<u8>) {
            self.routes
                .lock()
                .unwrap()
                .push((substr.into(), status, body));
        }

        fn asset(&self, path: &str, status: u16, bytes: Vec<u8>) {
            self.assets
                .lock()
                .unwrap()
                .insert(path.into(), (status, bytes));
        }

        fn releases_json(&self, versions: &[ReleaseSpec]) -> String {
            // (tag, prerelease, [(asset_name, url_path)])
            let items: Vec<String> = versions
            .iter()
            .map(|(tag, pre, assets)| {
                let a: Vec<String> = assets
                    .iter()
                    .map(|(n, p)| {
                        format!(
                            "{{\"name\":\"{n}\",\"browser_download_url\":\"{}{p}\",\"size\":100}}",
                            self.base
                        )
                    })
                    .collect();
                format!(
                    "{{\"tag_name\":\"{tag}\",\"name\":\"{tag}\",\"published_at\":\"2026-01-01T00:00:00Z\",\"body\":\"notes\",\"prerelease\":{pre},\"assets\":[{}]}}",
                    a.join(",")
                )
            })
            .collect();
            format!("[{}]", items.join(","))
        }
    }

    fn fake_binary(version: &str) -> Vec<u8> {
        // A shell script that answers --version like the real binary.
        format!("#!/bin/sh\necho \"remy {version}\"\n").into_bytes()
    }

    #[tokio::test]
    async fn no_update_when_current() {
        let hub = MockHub::start("", 200).await;
        let body = hub.releases_json(&[("v0.1.0", false, vec![])]);
        let hub = MockHub::start(&body, 200).await;
        let r = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap();
        assert!(!r.update_available);
        assert_eq!(r.latest.unwrap().tag, "v0.1.0");
    }

    #[tokio::test]
    async fn newer_stable_detected_prereleases_skipped() {
        let hub = MockHub::start("", 200).await;
        // prerelease flag true, semver-prerelease tags, AND a `nightly` tag
        // with the flag false: stable must skip all of them.
        let body = hub.releases_json(&[
            ("v0.1.0", false, vec![]),
            ("v0.2.0", false, vec![]),
            ("v0.3.0-beta", true, vec![]),
            ("v0.4.0-rc.1", false, vec![]),
            ("nightly-2026-01-01", false, vec![]),
        ]);
        let hub = MockHub::start(&body, 200).await;
        let r = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap();
        assert!(r.update_available);
        assert_eq!(r.latest.unwrap().tag, "v0.2.0");
        // Stable never advances merely because a newer commit/tag exists.
        let r = check(&hub.base, "o/r", Channel::Stable, &ver("0.2.0"))
            .await
            .unwrap();
        assert!(!r.update_available);
        // Nightly must not use the releases endpoint at all.
        let err = check(&hub.base, "o/r", Channel::Nightly, &ver("0.2.0"))
            .await
            .unwrap_err();
        assert!(err.to_string().contains("nightly::check"), "got: {err:#}");
    }

    #[test]
    fn stable_tag_filter() {
        assert!(is_stable_tag("v1.2.3"));
        assert!(is_stable_tag("1.2.3"));
        assert!(!is_stable_tag("v1.2.3-beta"));
        assert!(!is_stable_tag("v1.2.3-rc.1"));
        assert!(!is_stable_tag("v1.2.3-nightly"));
        assert!(!is_stable_tag("nightly"));
        assert!(!is_stable_tag("v1.2"));
    }

    #[test]
    fn transitions_compare_base_versions() {
        assert_eq!(
            base_transition(&ver("0.1.0"), &ver("0.2.0")),
            Transition::Upgrade
        );
        assert_eq!(
            base_transition(&ver("0.2.0"), &ver("0.1.0")),
            Transition::Downgrade
        );
        assert_eq!(
            base_transition(&ver("0.1.0"), &ver("0.1.0")),
            Transition::UpToDate
        );
        // nightly 0.2.0 install over stable 0.1.0 is an upgrade…
        assert_eq!(
            base_transition(&ver("0.1.0"), &ver("0.2.0-nightly")),
            Transition::Upgrade
        );
        // …and stable 0.1.0 over that nightly is a downgrade.
        assert_eq!(
            base_transition(&ver("0.2.0-nightly"), &ver("0.1.0")),
            Transition::Downgrade
        );
        // nightly -> same-base release joins the release line (upgrade).
        assert_eq!(
            base_transition(&ver("0.1.0-nightly"), &ver("0.1.0")),
            Transition::Upgrade
        );
    }

    #[test]
    fn channel_parse_roundtrip() {
        assert_eq!(Channel::parse("stable").unwrap(), Channel::Stable);
        assert_eq!(Channel::parse("Nightly").unwrap(), Channel::Nightly);
        assert!(Channel::parse("prerelease").is_err());
        assert_eq!(Channel::Stable.as_str(), "stable");
    }

    #[test]
    fn nightly_label_embeds_short_sha() {
        let l = nightly_label(&ver("0.1.0"), "abcdef1234567890");
        assert_eq!(l, "0.1.0-nightly+abcdef1");
    }

    #[tokio::test]
    async fn nightly_tracks_head_commit_not_releases() {
        // Commits route first: `/repos/o/r/commits...` also contains `/repos/o/r`.
        let hub = MockHub::start("[]", 200).await;
        hub.route(
        "/repos/o/r/commits",
        200,
        r#"[{"sha":"deadbee1234567890abcdef","commit":{"message":"fix the thing\n\nbody","committer":{"date":"2026-10-01T00:00:00Z"}}}]"#.as_bytes().to_vec(),
    );
        hub.route(
            "/repos/o/r",
            200,
            r#"{"default_branch":"trunk"}"#.as_bytes().to_vec(),
        );
        // Stable-versioned install: different lineage => update available,
        // and the display carries SHA, date, and message.
        let n = nightly::check(&hub.base, "o/r", "0.1.0").await.unwrap();
        assert_eq!(n.commit.branch, "trunk");
        assert_eq!(n.commit.short_sha(), "deadbee");
        assert!(n.update_available);
        let d = n.commit.display();
        assert!(d.contains("deadbee"), "got: {d}");
        assert!(d.contains("2026-10-01"), "got: {d}");
        assert!(d.contains("fix the thing"), "got: {d}");
        // Installed nightly already at HEAD => up to date (full and short SHA).
        let n = nightly::check(&hub.base, "o/r", "0.1.0-nightly+deadbee")
            .await
            .unwrap();
        assert!(!n.update_available);
        let n = nightly::check(&hub.base, "o/r", "0.1.0-nightly+deadbee1234567890abcdef")
            .await
            .unwrap();
        assert!(!n.update_available);
        // Unknown local build => behind HEAD.
        let n = nightly::check(&hub.base, "o/r", "unknown").await.unwrap();
        assert!(n.update_available);
        // Empty commit list is an explicit error, never "up to date".
        let hub2 = MockHub::start("[]", 200).await;
        hub2.route("/repos/o/r/commits", 200, b"[]".to_vec());
        hub2.route(
            "/repos/o/r",
            200,
            r#"{"default_branch":"main"}"#.as_bytes().to_vec(),
        );
        assert!(nightly::check(&hub2.base, "o/r", "0.1.0").await.is_err());
        // Rate limits fail loudly on the nightly path too.
        let hub3 = MockHub::start("[]", 200).await;
        hub3.route("/repos/o/r", 429, b"limited".to_vec());
        let err = nightly::check(&hub3.base, "o/r", "0.1.0")
            .await
            .unwrap_err();
        assert!(err.to_string().contains("rate limited"), "got: {err:#}");
    }

    #[test]
    fn nightly_install_refuses_untracked_files() {
        // Untracked files count as dirty: the updater never risks them.
        let dir = std::env::temp_dir().join(format!(
            "remy-night-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let git = |args: &[&str]| {
            std::process::Command::new("git")
                .args(args)
                .current_dir(&dir)
                .output()
                .unwrap()
        };
        git(&["init", "-q"]);
        git(&["config", "user.email", "t@t"]);
        git(&["config", "user.name", "t"]);
        git(&["checkout", "-qb", "main"]);
        std::fs::write(dir.join("f.txt"), "v1").unwrap();
        git(&["add", "."]);
        git(&["commit", "-qm", "init"]);
        std::fs::write(dir.join("scratch.txt"), "untracked").unwrap();
        let commit = nightly::NightlyCommit {
            sha: "abc".into(),
            date: String::new(),
            message: String::new(),
            branch: "main".into(),
        };
        let err = nightly::install_commit(&dir, &commit, &ver("0.1.0")).unwrap_err();
        assert!(err.to_string().contains("dirty"), "got: {err:#}");
        assert!(
            nightly::source_build_instructions(&commit, "o/r").contains("cargo build --release")
        );
    }

    #[test]
    fn nightly_build_failure_rolls_back_commit() {
        // No Cargo.toml here: `cargo build` fails fast, exercising rollback.
        let dir = std::env::temp_dir().join(format!(
            "remy-nrb-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let git = |args: &[&str]| {
            std::process::Command::new("git")
                .args(args)
                .current_dir(&dir)
                .output()
                .unwrap()
        };
        git(&["init", "-q"]);
        git(&["config", "user.email", "t@t"]);
        git(&["config", "user.name", "t"]);
        git(&["checkout", "-qb", "main"]);
        std::fs::write(dir.join("f.txt"), "v1").unwrap();
        git(&["add", "."]);
        git(&["commit", "-qm", "one"]);
        let sha1 = String::from_utf8_lossy(&git(&["rev-parse", "HEAD"]).stdout)
            .trim()
            .to_string();
        std::fs::write(dir.join("f.txt"), "v2").unwrap();
        git(&["commit", "-qam", "two"]);
        let sha2 = String::from_utf8_lossy(&git(&["rev-parse", "HEAD"]).stdout)
            .trim()
            .to_string();
        // Move back to sha1 (clean), then install sha2 WITHOUT origin: the
        // fetch fails first — so add a local `origin` remote pointing at self.
        // Clone as the install workdir, parked at sha1 (detached, clean):
        // origin/main == sha2, so fetch + ff to sha2, then cargo build fails
        // (no manifest) => reset to sha1.
        let clone = std::env::temp_dir().join(format!(
            "remy-nrb-c-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let st = std::process::Command::new("git")
            .args([
                "-c",
                "protocol.file.allow=always",
                "clone",
                "-q",
                dir.to_str().unwrap(),
                clone.to_str().unwrap(),
            ])
            .output()
            .unwrap();
        assert!(st.status.success());
        let cgit = |args: &[&str]| {
            std::process::Command::new("git")
                .args(args)
                .current_dir(&clone)
                .output()
                .unwrap()
        };
        cgit(&["config", "user.email", "t@t"]);
        cgit(&["checkout", "-q", &sha1]);
        let commit = nightly::NightlyCommit {
            sha: sha2.clone(),
            date: String::new(),
            message: String::new(),
            branch: "main".into(),
        };
        let err = nightly::install_commit(&clone, &commit, &ver("0.1.0")).unwrap_err();
        assert!(err.to_string().contains("failed"), "got: {err:#}");
        let head = String::from_utf8_lossy(&cgit(&["rev-parse", "HEAD"]).stdout)
            .trim()
            .to_string();
        assert_eq!(head, sha1, "rollback must restore the previous commit");
    }

    #[tokio::test]
    async fn rate_limit_and_malformed_surface_as_errors() {
        let hub = MockHub::start("[]", 429).await;
        let err = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap_err();
        assert!(err.to_string().contains("rate limited"), "got: {err:#}");
        let hub = MockHub::start("this is not json", 200).await;
        assert!(check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .is_err());
        // Non-semver tags are ignored, not fatal.
        let hub = MockHub::start("", 200).await;
        let body = hub.releases_json(&[("nightly", false, vec![]), ("v0.1.0", false, vec![])]);
        let hub = MockHub::start(&body, 200).await;
        let r = check(&hub.base, "o/r", Channel::Stable, &ver("0.0.1"))
            .await
            .unwrap();
        assert_eq!(r.latest.unwrap().tag, "v0.1.0");
    }

    #[tokio::test]
    async fn install_verifies_then_replaces_with_rollback() {
        let (asset_name, sum_name) = raw_asset_names();
        let good = fake_binary("0.2.0");
        let sum = sha256_hex(&good);
        let hub = MockHub::start("", 200).await;
        let body = hub.releases_json(&[(
            "v0.2.0",
            false,
            vec![
                (asset_name.as_str(), "/dl/bin"),
                (sum_name.as_str(), "/dl/sum"),
            ],
        )]);
        let hub = MockHub::start(&body, 200).await;
        hub.asset("/dl/bin", 200, good.clone());
        hub.asset(
            "/dl/sum",
            200,
            format!("{sum}  {asset_name}\n").into_bytes(),
        );

        let dir = std::env::temp_dir().join(format!(
            "remy-upd-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let dest = dir.join("remy");
        // Previous binary reports the old version.
        std::fs::write(&dest, fake_binary("0.1.0")).unwrap();

        let rel = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap()
            .latest
            .unwrap();
        std::env::set_var("REMY_UPDATE_INSECURE_HTTP", "1");
        // Point asset URLs at the mock hub explicitly.
        let mut rel = rel;
        for a in &mut rel.assets {
            if a.name == asset_name {
                a.download_url = format!("{}/dl/bin", hub.base);
            } else {
                a.download_url = format!("{}/dl/sum", hub.base);
            }
        }
        let rep = install_release(&rel, &dest, &ver("0.2.0")).await.unwrap();
        assert_eq!(rep.installed_version, "0.2.0");
        assert!(!rep.rolled_back);
        // Installed binary really is the new one.
        let out = std::process::Command::new(&dest)
            .arg("--version")
            .output()
            .unwrap();
        assert!(String::from_utf8_lossy(&out.stdout).contains("0.2.0"));
    }

    #[tokio::test]
    async fn keep_backup_retains_replaced_binary_and_rolls_back() {
        let (asset_name, sum_name) = raw_asset_names();
        let good = fake_binary("0.2.0");
        let sum = sha256_hex(&good);
        let hub = MockHub::start("", 200).await;
        let body = hub.releases_json(&[(
            "v0.2.0",
            false,
            vec![
                (asset_name.as_str(), "/dl/bin"),
                (sum_name.as_str(), "/dl/sum"),
            ],
        )]);
        let hub = MockHub::start(&body, 200).await;
        hub.asset("/dl/bin", 200, good.clone());
        hub.asset(
            "/dl/sum",
            200,
            format!("{sum}  {asset_name}\n").into_bytes(),
        );
        let dir = std::env::temp_dir().join(format!(
            "remy-upd-keep-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let dest = dir.join("remy");
        std::fs::write(&dest, fake_binary("0.1.0")).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&dest, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        std::env::set_var("REMY_UPDATE_INSECURE_HTTP", "1");
        let mut rel = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap()
            .latest
            .unwrap();
        for a in &mut rel.assets {
            if a.name == asset_name {
                a.download_url = format!("{}/dl/bin", hub.base);
            } else {
                a.download_url = format!("{}/dl/sum", hub.base);
            }
        }
        let backups = dir.join("backups");
        let rep = install_release_keep_backup(&rel, &dest, &ver("0.2.0"), &backups)
            .await
            .unwrap();
        assert_eq!(rep.installed_version, "0.2.0");
        // The replaced 0.1.0 binary survives in backups/.
        assert_eq!(home::list_backups(&backups).len(), 1);
        // Rollback restores 0.1.0 and keeps both binaries in the set.
        let line = home::rollback_binary(&dest, &backups).unwrap();
        assert!(line.contains("0.1.0"), "got: {line}");
        let out = std::process::Command::new(&dest)
            .arg("--version")
            .output()
            .unwrap();
        assert!(String::from_utf8_lossy(&out.stdout).contains("0.1.0"));
    }

    #[tokio::test]
    async fn checksum_mismatch_refuses_and_keeps_old_binary() {
        let (asset_name, sum_name) = raw_asset_names();
        let hub = MockHub::start("", 200).await;
        let body = hub.releases_json(&[(
            "v0.2.0",
            false,
            vec![
                (asset_name.as_str(), "/dl/bin"),
                (sum_name.as_str(), "/dl/sum"),
            ],
        )]);
        let hub = MockHub::start(&body, 200).await;
        hub.asset("/dl/bin", 200, fake_binary("0.9.9-evil"));
        hub.asset(
            "/dl/sum",
            200,
            format!("{}  {asset_name}\n", "0".repeat(64)).into_bytes(),
        );

        std::env::set_var("REMY_UPDATE_INSECURE_HTTP", "1");
        let dir = std::env::temp_dir().join(format!(
            "remy-upd2-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let dest = dir.join("remy");
        std::fs::write(&dest, fake_binary("0.1.0")).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&dest, std::fs::Permissions::from_mode(0o755)).unwrap();
        }

        let mut rel = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap()
            .latest
            .unwrap();
        for a in &mut rel.assets {
            if a.name == asset_name {
                a.download_url = format!("{}/dl/bin", hub.base);
            } else {
                a.download_url = format!("{}/dl/sum", hub.base);
            }
        }
        let err = install_release(&rel, &dest, &ver("0.2.0"))
            .await
            .unwrap_err();
        assert!(
            err.to_string().contains("checksum mismatch"),
            "got: {err:#}"
        );
        // Old binary untouched and still healthy.
        let out = std::process::Command::new(&dest)
            .arg("--version")
            .output()
            .unwrap();
        assert!(String::from_utf8_lossy(&out.stdout).contains("0.1.0"));
    }

    #[tokio::test]
    async fn missing_checksum_or_asset_fails_closed() {
        let (asset_name, _) = raw_asset_names();
        let hub = MockHub::start("", 200).await;
        // No checksum asset at all.
        let body = hub.releases_json(&[("v0.2.0", false, vec![(asset_name.as_str(), "/dl/bin")])]);
        let hub = MockHub::start(&body, 200).await;
        hub.asset("/dl/bin", 200, fake_binary("0.2.0"));
        let rel = check(&hub.base, "o/r", Channel::Stable, &ver("0.1.0"))
            .await
            .unwrap()
            .latest
            .unwrap();
        std::env::set_var("REMY_UPDATE_INSECURE_HTTP", "1");
        let dir = std::env::temp_dir().join(format!(
            "remy-upd3-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let err = install_release(&rel, &dir.join("remy"), &ver("0.2.0"))
            .await
            .unwrap_err();
        assert!(err.to_string().contains("checksum"), "got: {err:#}");
    }

    #[test]
    fn checksum_parser_accepts_common_forms() {
        let good = "ab".repeat(32);
        assert_eq!(
            parse_checksum_file(&format!("{good}  remy-x"), "remy-x").unwrap(),
            good
        );
        assert_eq!(parse_checksum_file(&good, "remy-x").unwrap(), good);
        assert!(parse_checksum_file("nonsense", "remy-x").is_err());
    }

    #[test]
    fn source_update_refuses_dirty_trees() {
        let dir = std::env::temp_dir().join(format!(
            "remy-src-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let git = |args: &[&str]| {
            std::process::Command::new("git")
                .args(args)
                .current_dir(&dir)
                .output()
                .unwrap()
        };
        git(&["init", "-q"]);
        git(&["config", "user.email", "t@t"]);
        git(&["config", "user.name", "t"]);
        std::fs::write(dir.join("f.txt"), "v1").unwrap();
        git(&["add", "."]);
        git(&["commit", "-qm", "init"]);
        // Dirty: untracked modification.
        std::fs::write(dir.join("f.txt"), "v2-dirty").unwrap();
        let err = source::inspect(&dir, "HEAD").unwrap_err();
        assert!(err.to_string().contains("dirty"), "got: {err:#}");
    }
}
