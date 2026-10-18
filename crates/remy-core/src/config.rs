//! Human-readable TOML configuration. Secrets live in OS keychain / env, never here.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RemyConfig {
    #[serde(default = "default_interface")]
    pub default_interface: String,
    #[serde(default)]
    pub main: ModelRoleConfig,
    #[serde(default)]
    pub subagent: ModelRoleConfig,
    #[serde(default)]
    pub compression: CompressionModelConfig,
    #[serde(default)]
    pub memory_model: ModelRoleConfig,
    #[serde(default)]
    pub embeddings: ModelRoleConfig,
    #[serde(default)]
    pub vision: ModelRoleConfig,
    #[serde(default)]
    pub speech: SpeechConfig,
    #[serde(default)]
    pub compression_ctl: CompressionCtl,
    #[serde(default)]
    pub memory_ctl: MemoryCtl,
    #[serde(default)]
    pub vault: VaultConfig,
    #[serde(default)]
    pub security: SecurityConfig,
    #[serde(default)]
    pub subagents: SubagentConfig,
    #[serde(default)]
    pub discord: DiscordConfig,
    #[serde(default)]
    pub data_dir: Option<PathBuf>,
    #[serde(default)]
    pub providers: HashMap<String, ProviderConfig>,
}

fn default_interface() -> String {
    "tui".into()
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ModelRoleConfig {
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    pub timeout_secs: u64,
    #[serde(default)]
    pub max_retries: u32,
    #[serde(default)]
    pub fallback_provider: String,
    #[serde(default)]
    pub fallback_model: String,
    #[serde(default)]
    pub context_window: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompressionModelConfig {
    #[serde(default = "d_provider")]
    pub provider: String,
    #[serde(default = "d_model")]
    pub model: String,
    #[serde(default)]
    pub base_url: String,
    #[serde(default = "d_timeout")]
    pub timeout_secs: u64,
    #[serde(default = "d_retries")]
    pub max_retries: u32,
    #[serde(default)]
    pub fallback_provider: String,
    #[serde(default)]
    pub fallback_model: String,
}
impl Default for CompressionModelConfig {
    fn default() -> Self {
        Self {
            provider: d_provider(),
            model: d_model(),
            base_url: String::new(),
            timeout_secs: d_timeout(),
            max_retries: d_retries(),
            fallback_provider: String::new(),
            fallback_model: String::new(),
        }
    }
}
fn d_provider() -> String {
    "openai".into()
}
fn d_model() -> String {
    "gpt-4o-mini".into()
}
fn d_timeout() -> u64 {
    120
}
fn d_retries() -> u32 {
    2
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompressionCtl {
    pub enabled: bool,
    pub threshold_tokens: u32,
    pub warning_tokens: u32,
    pub target_tokens: u32,
    pub protected_recent: usize,
    pub reserve_output: u32,
    pub show_summary_in_chat: bool,
}
impl Default for CompressionCtl {
    fn default() -> Self {
        Self {
            enabled: true,
            threshold_tokens: 40_000,
            warning_tokens: 32_000,
            target_tokens: 12_000,
            protected_recent: 10,
            reserve_output: 4_000,
            show_summary_in_chat: true,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MemoryCtl {
    pub auto_learn: bool,
    pub review_before_write: bool,
    pub maintenance_schedule: String,
    pub max_note_size_bytes: usize,
}
impl Default for MemoryCtl {
    fn default() -> Self {
        Self {
            auto_learn: true,
            review_before_write: false,
            maintenance_schedule: "daily 02:00".into(),
            max_note_size_bytes: 32_768,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct VaultConfig {
    #[serde(default)]
    pub path: PathBuf,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SecurityConfig {
    pub require_approval_for_dangerous: bool,
    pub approval_timeout_secs: u64,
}
impl Default for SecurityConfig {
    fn default() -> Self {
        Self {
            require_approval_for_dangerous: true,
            approval_timeout_secs: 300,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SubagentConfig {
    pub max_concurrency: usize,
    pub max_depth: u32,
    pub default_timeout_secs: u64,
}
impl Default for SubagentConfig {
    fn default() -> Self {
        Self {
            max_concurrency: 4,
            max_depth: 2,
            default_timeout_secs: 600,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct DiscordConfig {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub approved_user_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SpeechConfig {
    #[serde(default)]
    pub transcription_provider: String,
    #[serde(default)]
    pub transcription_model: String,
    #[serde(default)]
    pub tts_provider: String,
    #[serde(default)]
    pub tts_model: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ProviderConfig {
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    pub api_key_env: String,
    #[serde(default)]
    pub kind: String,
}

impl Default for RemyConfig {
    fn default() -> Self {
        Self {
            default_interface: "tui".into(),
            main: ModelRoleConfig {
                provider: "openai".into(),
                model: "gpt-4o".into(),
                timeout_secs: 120,
                max_retries: 2,
                context_window: 128_000,
                ..Default::default()
            },
            subagent: ModelRoleConfig {
                provider: "openai".into(),
                model: "gpt-4o-mini".into(),
                timeout_secs: 120,
                max_retries: 2,
                context_window: 128_000,
                ..Default::default()
            },
            compression: CompressionModelConfig::default(),
            memory_model: ModelRoleConfig {
                provider: "openai".into(),
                model: "gpt-4o-mini".into(),
                timeout_secs: 120,
                max_retries: 2,
                context_window: 128_000,
                ..Default::default()
            },
            embeddings: ModelRoleConfig::default(),
            vision: ModelRoleConfig::default(),
            speech: SpeechConfig::default(),
            compression_ctl: CompressionCtl::default(),
            memory_ctl: MemoryCtl::default(),
            vault: VaultConfig::default(),
            security: SecurityConfig::default(),
            subagents: SubagentConfig::default(),
            discord: DiscordConfig::default(),
            data_dir: None,
            providers: HashMap::new(),
        }
    }
}

impl RemyConfig {
    pub fn load(path: &std::path::Path) -> anyhow::Result<Self> {
        if !path.exists() {
            return Ok(Self::default());
        }
        let text = std::fs::read_to_string(path)?;
        Ok(toml::from_str(&text)?)
    }
    pub fn save(&self, path: &std::path::Path) -> anyhow::Result<()> {
        if let Some(p) = path.parent() {
            std::fs::create_dir_all(p)?;
        }
        std::fs::write(path, toml::to_string_pretty(self)?)?;
        Ok(())
    }
    /// Warn if compression threshold is inconsistent with the model context window.
    pub fn validate_compression(&self) -> Vec<String> {
        let mut w = Vec::new();
        let ctx = if self.main.context_window > 0 {
            self.main.context_window
        } else {
            128_000
        };
        let t = self.compression_ctl.threshold_tokens;
        if t + self.compression_ctl.reserve_output_tokens() >= ctx {
            w.push(format!("compression threshold {t} + reserve {} >= context window {ctx}; requests may fail before compression triggers", self.compression_ctl.reserve_output_tokens()));
        }
        if self.compression_ctl.target_tokens >= t {
            w.push("compression target >= threshold; compression would loop".into());
        }
        if t < 1_000 {
            w.push("compression threshold very low; expect frequent compression".into());
        }
        w
    }
}

impl CompressionCtl {
    pub fn reserve_output_tokens(&self) -> u32 {
        self.reserve_output
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn default_validates() {
        let c = RemyConfig::default();
        assert!(c.validate_compression().is_empty());
    }
    #[test]
    fn bad_target_warns() {
        let mut c = RemyConfig::default();
        c.compression_ctl.target_tokens = 90_000;
        assert!(!c.validate_compression().is_empty());
    }
    #[test]
    fn corrupt_config_is_a_recoverable_error() {
        // Corrupted TOML must produce an actionable error, never a panic
        // or a silent default that hides the problem.
        let dir = std::env::temp_dir().join(format!(
            "remy-cfg-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let bad = dir.join("config.toml");
        std::fs::write(&bad, "[main\nprovider = ").unwrap();
        let err = RemyConfig::load(&bad).unwrap_err();
        assert!(!format!("{err:#}").is_empty());
        // Missing file is fine (first run); corrupt file is not silent.
        let fresh = dir.join("missing.toml");
        assert!(RemyConfig::load(&fresh).is_ok());
    }
}
