//! Human-readable TOML configuration. Secrets live in OS keychain / env, never here.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RemyConfig {
    #[serde(default = "default_interface")]
    pub default_interface: String,
    /// Primary agent's own name (first-launch onboarding). Empty in old
    /// configs = fall back to "Remy"; setup/chat/GUI onboarding fills it.
    #[serde(default = "crate::identity::default_agent_name")]
    pub agent_name: String,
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
    pub browser: BrowserCtl,
    #[serde(default)]
    pub update: UpdateCtl,
    #[serde(default)]
    pub orchestration: OrchestrationCtl,
    #[serde(default)]
    pub routing: RoutingCtl,
    #[serde(default)]
    pub budgets: BudgetCtl,
    #[serde(default)]
    pub learning: LearningCtl,
    #[serde(default)]
    pub plugins: PluginCtl,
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
    /// Env var holding the credential. Empty = provider default
    /// (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, ...). Never a key itself.
    #[serde(default)]
    pub api_key_env: String,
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

fn def_true() -> bool {
    true
}
fn def_threshold() -> u32 {
    40_000
}
fn def_warning() -> u32 {
    32_000
}
fn def_target() -> u32 {
    12_000
}
fn def_protected() -> usize {
    10
}
fn def_reserve() -> u32 {
    4_000
}
fn def_schedule() -> String {
    "daily 02:00".into()
}
fn def_note_bytes() -> usize {
    32_768
}
fn def_concurrency() -> usize {
    4
}
fn def_depth() -> u32 {
    2
}
fn def_approval_timeout() -> u64 {
    300
}
fn def_job_timeout() -> u64 {
    600
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompressionCtl {
    #[serde(default = "def_true")]
    pub enabled: bool,
    #[serde(default = "def_threshold")]
    pub threshold_tokens: u32,
    #[serde(default = "def_warning")]
    pub warning_tokens: u32,
    #[serde(default = "def_target")]
    pub target_tokens: u32,
    #[serde(default = "def_protected")]
    pub protected_recent: usize,
    #[serde(default = "def_reserve")]
    pub reserve_output: u32,
    #[serde(default = "def_true")]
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
    #[serde(default = "def_true")]
    pub auto_learn: bool,
    #[serde(default)]
    pub review_before_write: bool,
    #[serde(default = "def_schedule")]
    pub maintenance_schedule: String,
    #[serde(default = "def_note_bytes")]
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
    #[serde(default = "def_true")]
    pub require_approval_for_dangerous: bool,
    #[serde(default = "def_approval_timeout")]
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
    #[serde(default = "def_concurrency")]
    pub max_concurrency: usize,
    #[serde(default = "def_depth")]
    pub max_depth: u32,
    #[serde(default = "def_job_timeout")]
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
    /// Guild channels the bot may answer in (DMs always allowed when the
    /// sender is approved; empty = DMs only). Replies/mentions in other
    /// channels never grant access.
    #[serde(default)]
    pub guild_channel_ids: Vec<String>,
    /// Optional fixed reply to unapproved senders (their content is still
    /// never processed). Empty = silent drop.
    #[serde(default)]
    pub unapproved_reply: String,
}

/// Browser automation. Empty `cdp_url` (default) disables the browser:
/// no connection is opened and `browser_*` tools are never registered,
/// so the agent cannot invoke a browser that isn't there.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct BrowserCtl {
    /// WebSocket debugger URL, e.g. `ws://127.0.0.1:9222/devtools/...`.
    /// Empty = browser automation disabled.
    #[serde(default)]
    pub cdp_url: String,
}

/// Update channel + automation policy. Channel only selects WHAT a check
/// compares against — switching never touches the installed binary.
/// Automatic installation stays OFF unless explicitly enabled.
fn default_channel() -> String {
    "stable".into()
}
fn default_repo() -> String {
    "callenflynn/Remy".into()
}
fn default_true() -> bool {
    true
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateCtl {
    /// `stable` (default) or `nightly`.
    #[serde(default = "default_channel")]
    pub channel: String,
    /// `owner/repo` on GitHub.
    #[serde(default = "default_repo")]
    pub repo: String,
    /// Background check at most once per 24h on chat/gui startup.
    #[serde(default = "default_true")]
    pub auto_check: bool,
    /// Background install of stable upgrades (rollback on failure).
    #[serde(default)]
    pub auto_install: bool,
}
impl Default for UpdateCtl {
    fn default() -> Self {
        Self {
            channel: "stable".into(),
            repo: "callenflynn/Remy".into(),
            auto_check: true,
            auto_install: false,
        }
    }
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

/// Multi-agent orchestration master switch. Default OFF: new chats use
/// the normal single-agent path and no swarm is spawned automatically.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrchestrationCtl {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default = "def_parallel")]
    pub max_parallel: usize,
    #[serde(default = "def_max_tasks")]
    pub max_tasks: usize,
    #[serde(default = "def_max_retries")]
    pub max_retries: u32,
    #[serde(default = "def_max_replans")]
    pub max_replans: u32,
}
fn def_parallel() -> usize {
    4
}
fn def_max_tasks() -> usize {
    32
}
fn def_max_retries() -> u32 {
    2
}
fn def_max_replans() -> u32 {
    3
}
impl Default for OrchestrationCtl {
    fn default() -> Self {
        Self {
            enabled: false,
            max_parallel: 4,
            max_tasks: 32,
            max_retries: 2,
            max_replans: 3,
        }
    }
}

/// One explicit task-category model assignment.
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct CategoryRule {
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub model: String,
    #[serde(default = "def_priority")]
    pub priority: u32,
}
fn def_priority() -> u32 {
    1
}

/// Model routing: default model + per-category rules + auto-routing
/// toggle (default OFF). When OFF, ordinary chats use the default and no
/// heuristic substitution happens.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RoutingCtl {
    #[serde(default)]
    pub auto_routing: bool,
    /// Allow explicit category selection to apply when auto is OFF.
    /// Default false: OFF means strictly default model.
    #[serde(default)]
    pub allow_explicit_when_off: bool,
    #[serde(default)]
    pub rules: Vec<CategoryRule>,
    #[serde(default = "def_max_failovers")]
    pub max_failovers: u32,
}
fn def_max_failovers() -> u32 {
    2
}
impl Default for RoutingCtl {
    fn default() -> Self {
        Self {
            auto_routing: false,
            allow_explicit_when_off: false,
            rules: vec![],
            max_failovers: 2,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct BudgetCtl {
    #[serde(default)]
    pub run_max_cents: i64,
    #[serde(default)]
    pub conversation_max_cents: i64,
    #[serde(default)]
    pub agent_max_cents: i64,
    #[serde(default)]
    pub request_max_cents: i64,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LearningCtl {
    #[serde(default = "def_true")]
    pub enabled: bool,
    #[serde(default)]
    pub auto_apply: bool,
}
impl Default for LearningCtl {
    fn default() -> Self {
        Self {
            enabled: true,
            auto_apply: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PluginCtl {
    #[serde(default)]
    pub dirs: Vec<PathBuf>,
    #[serde(default = "def_true")]
    pub require_approval_for_risky: bool,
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
            agent_name: crate::identity::default_agent_name(),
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
            browser: BrowserCtl::default(),
            update: UpdateCtl::default(),
            orchestration: OrchestrationCtl::default(),
            routing: RoutingCtl::default(),
            budgets: BudgetCtl::default(),
            learning: LearningCtl::default(),
            plugins: PluginCtl::default(),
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
    fn update_channel_defaults_stable_manual_install() {
        let c = RemyConfig::default();
        assert_eq!(c.update.channel, "stable");
        assert!(c.update.auto_check);
        assert!(!c.update.auto_install);
        // Roundtrip through TOML (what `remy update channel` persists).
        let mut c2 = c.clone();
        c2.update.channel = "nightly".into();
        let text = toml::to_string_pretty(&c2).unwrap();
        let back: RemyConfig = toml::from_str(&text).unwrap();
        assert_eq!(back.update.channel, "nightly");
        // Missing [update] in old configs still loads (serde default).
        let old: RemyConfig = toml::from_str("default_interface = \"tui\"\n").unwrap();
        assert_eq!(old.update.channel, "stable");
    }
    #[test]
    fn partial_tables_keep_their_defaults() {
        // A hand-edited config with a sparse [update] (or any other
        // section) must load with defaults for the missing keys — never
        // fail the whole file back to defaults silently.
        let c: RemyConfig = toml::from_str("[update]\nrepo = \"o/r\"\n").unwrap();
        assert_eq!(c.update.repo, "o/r");
        assert_eq!(c.update.channel, "stable");
        assert!(c.update.auto_check);
        assert!(!c.update.auto_install);
        let c: RemyConfig = toml::from_str("[compression_ctl]\nthreshold_tokens = 1000\n").unwrap();
        assert_eq!(c.compression_ctl.threshold_tokens, 1000);
        assert_eq!(c.compression_ctl.target_tokens, 12_000);
        assert!(c.compression_ctl.enabled);
        let c: RemyConfig = toml::from_str("[security]\n").unwrap();
        assert!(c.security.require_approval_for_dangerous);
        assert_eq!(c.security.approval_timeout_secs, 300);
        let c: RemyConfig = toml::from_str("[subagents]\nmax_depth = 5\n").unwrap();
        assert_eq!(c.subagents.max_depth, 5);
        assert_eq!(c.subagents.max_concurrency, 4);
        let c: RemyConfig = toml::from_str("[memory_ctl]\n").unwrap();
        assert!(c.memory_ctl.auto_learn);
        assert_eq!(c.memory_ctl.max_note_size_bytes, 32_768);
    }
    #[test]
    fn orchestration_and_routing_default_off() {
        let c = RemyConfig::default();
        assert!(!c.orchestration.enabled);
        assert!(!c.routing.auto_routing);
        assert!(!c.routing.allow_explicit_when_off);
        // Old configs without the new tables still load.
        let old: RemyConfig = toml::from_str("default_interface = \"tui\"\n").unwrap();
        assert!(!old.orchestration.enabled);
        assert!(!old.routing.auto_routing);
        // Explicit rules roundtrip.
        let mut c2 = c.clone();
        c2.routing.rules.push(CategoryRule {
            category: "coding".into(),
            provider: "acme".into(),
            model: "code-1".into(),
            priority: 1,
        });
        let text = toml::to_string_pretty(&c2).unwrap();
        let back: RemyConfig = toml::from_str(&text).unwrap();
        assert_eq!(back.routing.rules.len(), 1);
        assert_eq!(back.routing.rules[0].model, "code-1");
    }
    #[test]
    fn agent_name_defaults_migrates_and_roundtrips() {
        // Fresh default is a usable name.
        assert_eq!(RemyConfig::default().agent_name, "Remy");
        // Old configs without the key load with the default (backward compat).
        let old: RemyConfig = toml::from_str("default_interface = \"tui\"\n").unwrap();
        assert_eq!(old.agent_name, "Remy");
        // Custom names roundtrip through TOML.
        let c = RemyConfig {
            agent_name: "Ada".into(),
            ..RemyConfig::default()
        };
        let text = toml::to_string_pretty(&c).unwrap();
        let back: RemyConfig = toml::from_str(&text).unwrap();
        assert_eq!(back.agent_name, "Ada");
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
