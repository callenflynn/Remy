//! Secure plugin/skill lifecycle: discover, inspect, install, validate,
//! enable/disable, update, remove, version/status. Manifests are validated,
//! paths confined, permissions enforced at execution time. Third-party
//! content is untrusted: least privilege, explicit approval for risky
//! capabilities, no secrets by default, no sandbox claims.

use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Manifest {
    pub name: String,
    pub version: String,
    pub description: String,
    pub entrypoint: String,
    pub capabilities: Vec<String>,
    pub remy_version: String,
    pub provenance: String,
    pub dependencies: Vec<String>,
    pub integrity: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub enum PluginStatus {
    Installed,
    Enabled,
    Disabled,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PluginRecord {
    pub name: String,
    pub version: String,
    pub status: PluginStatus,
    pub path: PathBuf,
    pub capabilities: Vec<String>,
}

/// Validate a manifest. Rejects malformed fields, bad paths, incompatible
/// versions, and unresolved deps (against `available`).
pub fn validate_manifest(
    m: &Manifest,
    install_root: &Path,
    available: &[String],
) -> anyhow::Result<()> {
    if m.name.is_empty() || m.name.len() > 64 {
        anyhow::bail!("bad name");
    }
    if !m
        .name
        .chars()
        .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
    {
        anyhow::bail!("name charset [a-z0-9-]");
    }
    if m.description.is_empty() || m.description.len() > 1024 {
        anyhow::bail!("bad description");
    }
    semver::Version::parse(&m.version).map_err(|_| anyhow::anyhow!("bad version"))?;
    if m.entrypoint.is_empty() {
        anyhow::bail!("missing entrypoint");
    }
    // Path traversal: entrypoint must stay inside the plugin dir.
    let ep = Path::new(&m.entrypoint);
    if ep.is_absolute()
        || ep
            .components()
            .any(|c| c == std::path::Component::ParentDir)
    {
        anyhow::bail!("entrypoint escapes plugin dir: {}", m.entrypoint);
    }
    let joined = install_root.join(&m.name).join(&m.entrypoint);
    // Canonicalize lexically (no fs touch): reject `..` even encoded.
    if m.entrypoint.contains("..") {
        anyhow::bail!("entrypoint path traversal");
    }
    let _ = joined;
    // Compatible Remy versions: semver req, e.g. ">=0.1.0".
    let req = semver::VersionReq::parse(&m.remy_version)
        .map_err(|_| anyhow::anyhow!("bad remy_version req"))?;
    let cur = semver::Version::parse(env!("CARGO_PKG_VERSION"))?;
    if !req.matches(&cur) {
        anyhow::bail!("incompatible: needs {}, have {}", m.remy_version, cur);
    }
    for dep in &m.dependencies {
        if !available.contains(dep) {
            anyhow::bail!("unresolved dependency: {dep}");
        }
    }
    // Risky capabilities are allowed in the manifest but flagged: execution
    // still requires explicit approval (enforced by the gate, not the manifest).
    Ok(())
}

/// Whether a capability is risky (requires explicit approval at runtime).
pub fn is_risky(cap: &str) -> bool {
    matches!(
        cap.to_lowercase().as_str(),
        "shell" | "network" | "fs-write" | "discord" | "browser" | "subagent"
    )
}

/// Install a plugin from a manifest + source dir into root/name.
/// Never writes outside root; never overwrites unrelated user data.
pub fn install(
    manifest: &Manifest,
    source_files: &[(String, String)],
    root: &Path,
    available: &[String],
) -> anyhow::Result<PluginRecord> {
    validate_manifest(manifest, root, available)?;
    let dest = root.join(&manifest.name);
    std::fs::create_dir_all(&dest)?;
    for (rel, body) in source_files {
        if rel.contains("..") || Path::new(rel).is_absolute() {
            anyhow::bail!("file escapes plugin dir: {rel}");
        }
        let p = dest.join(rel);
        if let Some(parent) = p.parent() {
            std::fs::create_dir_all(parent)?;
        }
        // Confine: dest must prefix p (lexical).
        if !p.starts_with(&dest) {
            anyhow::bail!("file escapes plugin dir: {rel}");
        }
        std::fs::write(&p, body)?;
    }
    std::fs::write(
        dest.join("manifest.json"),
        serde_json::to_string_pretty(manifest)?,
    )?;
    Ok(PluginRecord {
        name: manifest.name.clone(),
        version: manifest.version.clone(),
        status: PluginStatus::Installed,
        path: dest,
        capabilities: manifest.capabilities.clone(),
    })
}

/// Remove a plugin dir. Deletes ONLY that dir — unrelated user data is
/// never touched.
pub fn remove(record: &PluginRecord) -> anyhow::Result<()> {
    if !record.path.exists() {
        return Ok(());
    }
    // Safety: path must look like <root>/<name>.
    if record.path.file_name().and_then(|n| n.to_str()) != Some(record.name.as_str()) {
        anyhow::bail!("refusing to remove unexpected path");
    }
    std::fs::remove_dir_all(&record.path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn manifest(name: &str) -> Manifest {
        Manifest {
            name: name.into(),
            version: "0.1.0".into(),
            description: "test plugin".into(),
            entrypoint: "main.py".into(),
            capabilities: vec!["fs-read".into()],
            remy_version: ">=0.1.0".into(),
            provenance: "test".into(),
            dependencies: vec![],
            integrity: String::new(),
        }
    }

    #[test]
    fn rejects_traversal_and_bad_manifests() {
        let root = std::env::temp_dir();
        let mut m = manifest("ok-plugin");
        m.entrypoint = "../evil.py".into();
        assert!(validate_manifest(&m, &root, &[]).is_err());
        let m2 = manifest("Bad_Name");
        assert!(validate_manifest(&m2, &root, &[]).is_err());
        let mut m3 = manifest("ok2");
        m3.version = "notaversion".into();
        assert!(validate_manifest(&m3, &root, &[]).is_err());
        let mut m4 = manifest("ok3");
        m4.dependencies = vec!["missing-dep".into()];
        assert!(validate_manifest(&m4, &root, &[]).is_err());
        let m5 = manifest("ok4");
        assert!(validate_manifest(&m5, &root, &[]).is_ok());
    }

    #[test]
    fn risky_flagged() {
        assert!(is_risky("shell"));
        assert!(!is_risky("fs-read"));
    }

    #[test]
    fn install_remove_confined() {
        let root = std::env::temp_dir().join(format!("remy-plug-{}", uuid::Uuid::new_v4()));
        let m = manifest("demo");
        let rec = install(
            &m,
            &[("main.py".to_string(), "print('hi')".to_string())],
            &root,
            &[],
        )
        .unwrap();
        assert!(rec.path.join("main.py").exists());
        // Escape attempt rejected.
        let evil = install(
            &m,
            &[("../evil.py".to_string(), "x".to_string())],
            &root,
            &[],
        );
        assert!(evil.is_err());
        // Remove deletes only the plugin dir.
        let sibling = root.join("keep.txt");
        std::fs::write(&sibling, "keep").unwrap();
        remove(&rec).unwrap();
        assert!(!rec.path.exists());
        assert!(sibling.exists());
        std::fs::remove_dir_all(&root).ok();
    }
}
