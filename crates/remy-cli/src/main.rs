//! remy: single binary. `remy setup` (first-run wizard), `remy chat`
//! (TUI), `remy gui`, plus doctor/diagnostics, memory, skills, jobs,
//! approvals, compress/usage, import/export.

mod ops;
mod runtime;

use remy_core::ToolDriver as _;
use remy_scheduler::JobExecutor;

use anyhow::{Context, Result};
use clap::{Parser, Subcommand};
use std::path::PathBuf;

#[derive(Parser)]
#[command(name = "remy", version, about = "Remy — Rust-native personal AI agent")]
struct Cli {
    #[command(subcommand)]
    cmd: Option<Cmd>,
    /// Config path override
    #[arg(long, global = true)]
    config: Option<PathBuf>,
}

#[derive(Subcommand)]
enum Cmd {
    /// First-run wizard: interface, provider, vault, compression, memory, Discord
    Setup,
    /// Start the TUI (default)
    Chat,
    /// Start the GUI (same engine)
    Gui,
    /// Validate config, providers, vault, index, approvals
    Doctor,
    /// Update channels: check/install/status, stable|nightly
    Update {
        #[command(subcommand)]
        op: UpdateOp,
    },
    /// Compress a conversation now (default: most recent)
    Compress {
        /// Conversation id or id prefix
        id: Option<String>,
    },
    /// Show token usage + compression settings/events
    Usage,
    /// Memory search / maintenance
    Memory {
        #[command(subcommand)]
        op: MemoryOp,
    },
    /// Skills: list/load/create
    Skills {
        #[command(subcommand)]
        op: SkillOp,
    },
    /// Scheduled jobs: add/list/run/remove
    Jobs {
        #[command(subcommand)]
        op: JobOp,
    },
    /// Approval queue: list/approve/deny
    Approvals {
        #[command(subcommand)]
        op: ApprovalOp,
    },
    /// Export/import conversations
    Export {
        out: PathBuf,
        /// Conversation id or prefix (default: most recent)
        #[arg(long)]
        id: Option<String>,
    },
    Import {
        path: PathBuf,
    },
    /// Analytics dashboard (real persisted usage; empty state when none)
    Dashboard {
        #[arg(long)]
        provider: Option<String>,
        #[arg(long)]
        from: Option<String>,
        #[arg(long)]
        to: Option<String>,
        #[arg(long, default_value = "requests")]
        metric: String,
    },
    /// Explain which model a task would use (records reason)
    Route {
        text: String,
        #[arg(long)]
        category: Option<String>,
        #[arg(long, default_value_t = false)]
        needs_tools: bool,
        #[arg(long, default_value_t = false)]
        needs_long: bool,
    },
    /// Multi-agent orchestration toggle (default OFF)
    Orchestrate {
        op: String,
    },
    /// Inspect learned patterns (reversible)
    Learn {
        op: String,
    },
    /// Plugin lifecycle
    Plugins {
        op: String,
        arg: Option<String>,
    },
    /// Checkpoint recovery
    Recover {
        op: String,
        arg: Option<String>,
    },
    /// Show or change the primary agent's own name
    Identity {
        /// New name (empty = show current). Validated, persisted.
        name: Option<String>,
    },
    /// Show installed version, channel, commit, and install root.
    Version,
}

#[derive(Subcommand)]
enum MemoryOp {
    Search { query: String },
    Maintain,
    Stats,
}

#[derive(Subcommand)]
enum SkillOp {
    List,
    Load { name: String },
    Create { name: String },
}

#[derive(Subcommand)]
enum JobOp {
    List,
    Add {
        name: String,
        schedule: String,
        task: String,
    },
    Remove {
        id: String,
    },
    /// Execute a job now through the unattended agent runner (safe steps
    /// run; protected actions are denied-and-recorded, never run blind).
    Run {
        id: String,
    },
    Enable {
        id: String,
    },
    Disable {
        id: String,
    },
}

#[derive(Debug, Clone, Subcommand)]
enum UpdateOp {
    /// Show the current channel, or switch to `stable`|`nightly`.
    /// Switching never touches the installed binary; a switch that would
    /// make `install` a downgrade needs `--yes`.
    Channel {
        name: Option<String>,
        #[arg(long)]
        yes: bool,
    },
    /// Check the selected channel for an update (writes update-status.json).
    Check,
    /// Install the verified update. Shows stable-vs-nightly kind first;
    /// downgrades and cross-line moves need confirmation (`--yes`).
    Install {
        /// Stable: release tag (default: latest). Nightly: commit SHA
        /// (default: checked HEAD).
        #[arg(long)]
        version: Option<String>,
        #[arg(long)]
        yes: bool,
    },
    /// Installed version, channel, latest known check.
    Status,
    /// Restore the newest retained binary from backups/ (reversible:
    /// the current binary is itself backed up first).
    Rollback,
    /// Verify install health without touching user data: recreate
    /// missing home directories, check the binary and manifest, report.
    Repair,
}

#[derive(Debug, Clone, Subcommand)]
enum ApprovalOp {
    /// Show the persisted security-audit trail. Live approve/deny happens
    /// inside `remy chat` at the moment of request (fail closed otherwise).
    List,
}

/// Self-contained home root when this binary runs from a `~/remy`-style
/// installation (see `remy-update::home`); `None` for legacy checkouts.
fn install_home() -> Option<PathBuf> {
    remy_update::home::resolve_home()
}

fn config_path(over: Option<PathBuf>) -> PathBuf {
    if let Some(p) = over {
        return p;
    }
    if let Some(root) = install_home() {
        return remy_update::home::HomeLayout::new(&root).config_file();
    }
    let base = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".into());
    PathBuf::from(base)
        .join(".config")
        .join("remy")
        .join("config.toml")
}

fn data_dir() -> PathBuf {
    if let Some(root) = install_home() {
        return remy_update::home::HomeLayout::new(&root).data;
    }
    let base = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".into());
    PathBuf::from(base)
        .join(".local")
        .join("share")
        .join("remy")
}

/// Where replaced binaries are retained for `remy update rollback`:
/// `<home>/backups` for self-contained installs, else a `backups`
/// directory next to the legacy data dir.
fn backups_dir() -> PathBuf {
    if let Some(root) = install_home() {
        return remy_update::home::HomeLayout::new(&root).backups;
    }
    data_dir().join("backups")
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .init();
    let cli = Cli::parse();
    let cfg_path = config_path(cli.config);
    match cli.cmd.unwrap_or(Cmd::Chat) {
        Cmd::Setup => setup_wizard(&cfg_path).await,
        Cmd::Chat => chat_cmd(&cfg_path).await,
        Cmd::Gui => gui_cmd(&cfg_path).await,
        Cmd::Doctor => doctor(&cfg_path).await,
        Cmd::Update { op } => update_cmd(&cfg_path, op).await,
        Cmd::Compress { id } => {
            let cfg = remy_core::RemyConfig::load(&cfg_path).unwrap_or_default();
            let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
            let target = match id {
                Some(given) => store
                    .list_conversations()?
                    .into_iter()
                    .map(|r| r.0)
                    .find(|cid| cid == &given || cid.starts_with(&given))
                    .ok_or_else(|| anyhow::anyhow!("unknown conversation {given}"))?,
                None => store
                    .list_conversations()?
                    .into_iter()
                    .map(|r| r.0)
                    .next()
                    .ok_or_else(|| anyhow::anyhow!("no conversations yet"))?,
            };
            // Load into a throwaway manager (per-conversation lock; others untouched).
            let mgr = remy_core::ConversationManager::new();
            let meta = store
                .list_conversations()?
                .into_iter()
                .find(|r| r.0 == target)
                .unwrap();
            mgr.insert(remy_core::Conversation {
                id: target.clone(),
                title: meta.1,
                model: meta.3,
                provider: meta.2,
                messages: Vec::new(),
                active_summary: None,
                created_at: chrono::Utc::now(),
                updated_at: chrono::Utc::now(),
            })
            .await;
            runtime::load_persisted(&mgr, &store, &target).await?;
            let ccfg = remy_compression::CompressionConfig {
                enabled: true,
                threshold_tokens: cfg.compression_ctl.threshold_tokens,
                warning_tokens: cfg.compression_ctl.warning_tokens,
                target_tokens: cfg.compression_ctl.target_tokens,
                protected_recent: cfg.compression_ctl.protected_recent,
                reserve_output: cfg.compression_ctl.reserve_output,
            };
            // Dedicated compression model; local fallback when unreachable.
            let summarizer = runtime::ProviderSummarizer {
                endpoint: runtime::endpoint_for(
                    &remy_core::ModelRoleConfig {
                        provider: cfg.compression.provider.clone(),
                        model: cfg.compression.model.clone(),
                        base_url: cfg.compression.base_url.clone(),
                        api_key_env: String::new(),
                        timeout_secs: cfg.compression.timeout_secs,
                        max_retries: cfg.compression.max_retries,
                        ..Default::default()
                    },
                    &cfg,
                ),
                timeout: std::time::Duration::from_secs(120),
            };
            match remy_compression::auto_compress(&mgr, &store, &target, &ccfg, &summarizer)
                .await?
            {
                remy_compression::AutoCompressOutcome::Compressed {
                    before_tokens,
                    after_tokens,
                    summary_chars,
                } => println!(
                    "compressed {target}: {before_tokens} -> {after_tokens} tokens (summary {summary_chars} chars; originals retained)"
                ),
                remy_compression::AutoCompressOutcome::Skipped { reason } => {
                    println!("not compressed: {reason}")
                }
            }
            Ok(())
        }
        Cmd::Usage => usage_cmd(&cfg_path),
        Cmd::Dashboard {
            provider,
            from,
            to,
            metric,
        } => ops::dashboard(
            &cfg_path,
            provider.as_deref(),
            from.as_deref(),
            to.as_deref(),
            &metric,
        ),
        Cmd::Route {
            text,
            category,
            needs_tools,
            needs_long,
        } => ops::route(
            &cfg_path,
            &text,
            category.as_deref(),
            needs_tools,
            needs_long,
        ),
        Cmd::Orchestrate { op } => ops::orchestrate(&cfg_path, &op),
        Cmd::Learn { op } => ops::learn(&op),
        Cmd::Plugins { op, arg } => ops::plugins(&op, arg.as_deref()),
        Cmd::Recover { op, arg } => ops::recover(&op, arg.as_deref()),
        Cmd::Identity { name } => identity_cmd(&cfg_path, name.as_deref()),
        Cmd::Version => version_cmd(),
        Cmd::Memory { op } => memory_cmd(&cfg_path, op),
        Cmd::Skills { op } => skills_cmd(op),
        Cmd::Jobs { op } => jobs_cmd(&cfg_path, op).await,
        Cmd::Approvals { op } => approvals_cmd(op),
        Cmd::Export { out, id } => {
            let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
            let target = match id {
                Some(given) => store
                    .list_conversations()?
                    .into_iter()
                    .map(|r| r.0)
                    .find(|cid| cid == &given || cid.starts_with(&given))
                    .ok_or_else(|| anyhow::anyhow!("unknown conversation {given}"))?,
                None => store
                    .list_conversations()?
                    .into_iter()
                    .map(|r| r.0)
                    .next()
                    .ok_or_else(|| anyhow::anyhow!("no conversations yet"))?,
            };
            let json = store.export_conversation(&target)?;
            std::fs::write(&out, &json)?;
            println!(
                "exported {target} ({} bytes) -> {}",
                json.len(),
                out.display()
            );
            Ok(())
        }
        Cmd::Import { path } => {
            let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
            let json = std::fs::read_to_string(&path)
                .with_context(|| format!("read {}", path.display()))?;
            let id = store.import_conversation(&json)?;
            println!("imported {id} (pending flags cleared; history preserved)");
            Ok(())
        }
    }
}

async fn setup_wizard(cfg_path: &std::path::Path) -> Result<()> {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    let mut cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let stdin = tokio::io::stdin();
    let mut lines = BufReader::new(stdin).lines();
    let mut stdout = tokio::io::stdout();
    async fn ask(
        stdout: &mut tokio::io::Stdout,
        lines: &mut tokio::io::Lines<BufReader<tokio::io::Stdin>>,
        prompt: &str,
        def: &str,
    ) -> Result<String> {
        stdout
            .write_all(format!("{prompt} [{def}]: ").as_bytes())
            .await?;
        stdout.flush().await?;
        let l = lines.next_line().await?.unwrap_or_default();
        let l = l.trim();
        Ok(if l.is_empty() { def.into() } else { l.into() })
    }

    println!("== Remy first-run setup ==");
    // Agent naming first: the primary agent's own name, persisted before
    // anything else uses it. Empty input takes the default; invalid input
    // re-prompts (nothing is saved until the wizard completes, so an
    // interrupted setup asks again next launch).
    loop {
        let raw = ask(
            &mut stdout,
            &mut lines,
            "Name your agent (your assistant's own name)",
            "Remy",
        )
        .await?;
        match remy_core::identity::validate_agent_name(&raw) {
            Ok(name) => {
                cfg.agent_name = name;
                break;
            }
            Err(e) => println!("invalid name: {e:#} (max 48 chars, single line)"),
        }
    }
    println!("Your agent's name is {:?}.", cfg.agent_name);
    cfg.default_interface = ask(
        &mut stdout,
        &mut lines,
        "Default interface (tui/gui)",
        "tui",
    )
    .await?;
    cfg.main.provider = ask(&mut stdout, &mut lines, "Main provider", "openai").await?;
    cfg.main.model = ask(&mut stdout, &mut lines, "Main model", "gpt-4o").await?;
    cfg.main.base_url = ask(
        &mut stdout,
        &mut lines,
        "Custom base URL (empty = provider default)",
        "",
    )
    .await?;
    cfg.main.api_key_env = ask(
        &mut stdout,
        &mut lines,
        "Credential env var (empty = provider default)",
        "",
    )
    .await?;
    let vault_in = ask(
        &mut stdout,
        &mut lines,
        "Vault path (existing dir, new dir, or empty for default)",
        "",
    )
    .await?;
    let vault_path = if vault_in.is_empty() {
        remy_memory::vault::default_vault_path()
    } else {
        PathBuf::from(vault_in)
    };
    let _vault = remy_memory::ensure_default_vault(Some(&vault_path))?;
    cfg.vault.path = vault_path.clone();
    println!("vault ready at {}", vault_path.display());

    cfg.compression.provider = ask(
        &mut stdout,
        &mut lines,
        "Compression provider (independent!)",
        "openai",
    )
    .await?;
    cfg.compression.model =
        ask(&mut stdout, &mut lines, "Compression model", "gpt-4o-mini").await?;
    let thr: String = ask(
        &mut stdout,
        &mut lines,
        "Compression threshold tokens",
        "40000",
    )
    .await?;
    cfg.compression_ctl.threshold_tokens = thr.parse().unwrap_or(40_000);
    let disc = ask(&mut stdout, &mut lines, "Enable Discord? (y/N)", "N").await?;
    cfg.discord.enabled = disc.eq_ignore_ascii_case("y");
    if cfg.discord.enabled {
        let ids = ask(
            &mut stdout,
            &mut lines,
            "Approved user IDs (comma-separated)",
            "",
        )
        .await?;
        cfg.discord.approved_user_ids = ids
            .split(',')
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        println!("Paste bot token via REMY_DISCORD_TOKEN env (never in config).");
    }
    for w in cfg.validate_compression() {
        println!("warning: {w}");
    }
    cfg.save(cfg_path)?;
    // Real connectivity test against the configured endpoint (key presence
    // first; no key material printed).
    let ep = runtime::endpoint_for(&cfg.main, &cfg);
    for e in remy_providers::validate_endpoint("main", &ep) {
        println!("provider config: {e}");
    }
    match ep.test_connection().await {
        Ok(ok) => println!("provider check: {ok}"),
        Err(e) => println!("provider check skipped: {e:#} (set the key env and re-run doctor)"),
    }
    println!("setup complete: {}", cfg_path.display());
    Ok(())
}

/// Settings changed at runtime (GUI/TUI) without restarting. Persisted to
/// the config file AND applied to the live loop immediately.
#[derive(Debug, Default)]
struct LiveOverrides {
    model: Option<(String, String)>,
    compression_enabled: Option<bool>,
}

/// Outcome of one headless drive: finished text, or a turn paused on an
/// approval the caller (GUI/Discord) must resolve, then `resume`.
enum DriveOutcome {
    Done(String),
    Blocked(String),
}

/// Live chat state: engine + persistence + security + providers on one place.
struct Backend {
    engine: std::sync::Arc<remy_core::Engine>,
    store: remy_store::Store,
    conv: std::sync::Mutex<String>,
    known: std::sync::Mutex<std::collections::HashMap<String, usize>>,
    queue: std::sync::Arc<remy_security::ApprovalQueue>,
    slot: std::sync::Arc<runtime::ApprovalSlot>,
    /// Process-lifetime background jobs: shared by every turn's registry
    /// so `jobs list/stop` works across turns and shutdown kills them.
    jobs: std::sync::Arc<remy_tools::terminal::Jobs>,
    cfg: remy_core::RemyConfig,
    cfg_path: std::path::PathBuf,
    live: std::sync::Mutex<LiveOverrides>,
}

impl Backend {
    async fn current_id(&self) -> String {
        self.conv.lock().unwrap().clone()
    }
    async fn sync_persist(&self, conv_id: &str) -> Result<()> {
        let c = self
            .engine
            .conversations
            .get(conv_id)
            .await
            .ok_or_else(|| anyhow::anyhow!("no conversation"))?;
        let g = c.lock().await;
        let mut known = self.known.lock().unwrap();
        let n = known.entry(conv_id.to_string()).or_insert(0);
        runtime::persist_new(&self.store, conv_id, &g, n)?;
        self.store
            .save_conversation(conv_id, &g.title, &g.provider, &g.model, &g.updated_at)?;
        Ok(())
    }
    fn provider_configured(&self) -> bool {
        let ep = self.main_endpoint();
        !ep.api_key().is_empty()
    }
    /// Main endpoint honoring live GUI/TUI model overrides.
    fn main_endpoint(&self) -> remy_providers::ProviderEndpoint {
        let mut role = self.cfg.main.clone();
        if let Some((p, m)) = &self.live.lock().unwrap().model {
            role.provider = p.clone();
            role.model = m.clone();
        }
        runtime::endpoint_for(&role, &self.cfg)
    }
    fn compression_on(&self) -> bool {
        self.live
            .lock()
            .unwrap()
            .compression_enabled
            .unwrap_or(self.cfg.compression_ctl.enabled)
    }
    fn compression_endpoint(&self) -> remy_providers::ProviderEndpoint {
        runtime::endpoint_for(
            &remy_core::ModelRoleConfig {
                provider: self.cfg.compression.provider.clone(),
                model: self.cfg.compression.model.clone(),
                base_url: self.cfg.compression.base_url.clone(),
                api_key_env: String::new(),
                timeout_secs: self.cfg.compression.timeout_secs,
                max_retries: self.cfg.compression.max_retries,
                ..Default::default()
            },
            &self.cfg,
        )
    }
    /// Drive agent turns until completion WITHOUT stdin prompts: shared by
    /// the GUI and Discord paths. Compression is handled inline; approval
    /// blocks return to the caller for popup/queue resolution.
    async fn drive_turn(&self, conv_id: &str, memory: &str) -> Result<DriveOutcome> {
        let fallback = runtime::fallback_for(&self.cfg.main, &self.cfg);
        let model = runtime::ProviderDriver {
            primary: self.main_endpoint(),
            fallback,
            timeout: std::time::Duration::from_secs(self.cfg.main.timeout_secs.max(10)),
            max_retries: self.cfg.main.max_retries,
            context: memory.to_string(),
            agent_name: self.cfg.agent_name.clone(),
        };
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let mut registry = remy_tools::Registry::with_shared_jobs(
            &std::env::current_dir().unwrap_or(".".into()),
            &self.jobs,
        );
        // Browser tools exist only with a live CDP connection: configured
        // endpoint + successful handshake. Otherwise they stay
        // unregistered (unknown tool = fail closed).
        if !self.cfg.browser.cdp_url.trim().is_empty() {
            match remy_browser::Client::connect(self.cfg.browser.cdp_url.trim()).await {
                Ok(client) => {
                    for t in remy_browser::tools::all_tools(client) {
                        registry.register(t);
                    }
                }
                Err(e) => {
                    tracing::warn!("browser disabled: CDP connect failed ({e:#})");
                }
            }
        }
        let tools = runtime::GatedToolDriver {
            registry,
            queue: self.queue.clone(),
            slot: self.slot.clone(),
            ctx: remy_tools::ToolCtx {
                workdir: std::env::current_dir().unwrap_or(".".into()),
                cancel: rx,
            },
        };
        let approver = runtime::QueueApprover {
            queue: self.queue.clone(),
            slot: self.slot.clone(),
        };
        // Full-request estimate: memory context + serialized tool schemas
        // + framing count alongside history, so compression triggers
        // before the provider sees an over-limit request.
        let schema_chars: usize = tools.schemas().iter().map(|s| s.to_string().len()).sum();
        let policy = runtime::PolicyEstimator {
            threshold_tokens: self.cfg.compression_ctl.threshold_tokens,
            reserve_output: self.cfg.compression_ctl.reserve_output,
            enabled: self.compression_on(),
            extra_chars: memory.len() + schema_chars + 512,
        };
        let agent_loop = remy_core::AgentLoop::new(remy_core::TurnLimits::default());
        for _ in 0..4 {
            let outcome = agent_loop
                .run_turn_with_policy(remy_core::TurnCtx {
                    conversation_id: conv_id,
                    mgr: &self.engine.conversations,
                    model: &model,
                    tools: &tools,
                    cancel: remy_core::Token::new(),
                    approve: &approver,
                    policy: &policy,
                })
                .await?;
            self.sync_persist(conv_id).await?;
            match outcome {
                remy_core::AgentTurnOutcome::Completed { .. } => break,
                remy_core::AgentTurnOutcome::Cancelled => {
                    return Ok(DriveOutcome::Done("cancelled".into()));
                }
                remy_core::AgentTurnOutcome::Failed(e) => {
                    return Ok(DriveOutcome::Done(format!("failed: {e}")));
                }
                remy_core::AgentTurnOutcome::BlockedOnApproval { tool } => {
                    return Ok(DriveOutcome::Blocked(tool));
                }
                remy_core::AgentTurnOutcome::NeedsCompression {
                    input_tokens,
                    threshold,
                } => {
                    let summarizer = runtime::ProviderSummarizer {
                        endpoint: self.compression_endpoint(),
                        timeout: std::time::Duration::from_secs(120),
                    };
                    let ccfg = remy_compression::CompressionConfig {
                        enabled: true,
                        threshold_tokens: threshold,
                        warning_tokens: threshold.saturating_sub(8000),
                        target_tokens: self.cfg.compression_ctl.target_tokens,
                        protected_recent: self.cfg.compression_ctl.protected_recent,
                        reserve_output: self.cfg.compression_ctl.reserve_output,
                    };
                    match remy_compression::auto_compress(
                        &self.engine.conversations,
                        &self.store,
                        conv_id,
                        &ccfg,
                        &summarizer,
                    )
                    .await?
                    {
                        remy_compression::AutoCompressOutcome::Compressed { .. } => continue,
                        remy_compression::AutoCompressOutcome::Skipped { reason } => {
                            return Ok(DriveOutcome::Done(format!(
                                "context {input_tokens} over {threshold}; compression skipped: {reason}"
                            )));
                        }
                    }
                }
            }
        }
        // Latest assistant text is the turn result.
        let c = self.engine.conversations.get(conv_id).await.unwrap();
        let g = c.lock().await;
        let last = g
            .messages
            .iter()
            .rev()
            .find(|m| matches!(m.role, remy_core::Role::Assistant))
            .map(|m| m.content.clone())
            .unwrap_or_default();
        Ok(DriveOutcome::Done(last))
    }

    /// Headless message path (GUI/Discord): optional new user text, then
    /// drive. Never touches stdin; approval blocks come back as text and
    /// the UI resolves them via the approval queue + `resume`.
    async fn answer_headless(&self, conv_id: &str, text: Option<&str>) -> Result<String> {
        if let Some(t) = text {
            let c = self
                .engine
                .conversations
                .get(conv_id)
                .await
                .ok_or_else(|| anyhow::anyhow!("no conversation"))?;
            c.lock().await.push(remy_core::Message::user(t));
            self.sync_persist(conv_id).await?;
        }
        // Ground the turn in memory like the TUI path does.
        let c = self
            .engine
            .conversations
            .get(conv_id)
            .await
            .ok_or_else(|| anyhow::anyhow!("no conversation"))?;
        let last_user = c
            .lock()
            .await
            .messages
            .iter()
            .rev()
            .find(|m| matches!(m.role, remy_core::Role::User))
            .map(|m| m.content.clone())
            .unwrap_or_default();
        let memory = runtime::recall(&self.store, &self.cfg.vault.path, &last_user);
        if !self.provider_configured() {
            // Offline: mirror the TUI echo so GUI/Discord stay usable.
            let mut reply = match text {
                Some(t) => format!("(offline echo) {t}"),
                None => "(offline echo) resumed".into(),
            };
            if !memory.trim().is_empty() {
                let sources: String = memory
                    .lines()
                    .filter(|l| l.starts_with("[-memory:"))
                    .collect::<Vec<_>>()
                    .join("\n");
                reply.push_str(&format!("\nrelated notes:\n{sources}"));
            }
            c.lock()
                .await
                .push(remy_core::Message::assistant(reply.clone()));
            self.sync_persist(conv_id).await?;
            return Ok(reply);
        }
        match self.drive_turn(conv_id, &memory).await? {
            DriveOutcome::Done(s) => Ok(s),
            DriveOutcome::Blocked(tool) => Ok(format!(
                "blocked: {tool} (resolve in approvals, then continue)"
            )),
        }
    }

    /// One user message through the real agent loop (or offline echo when
    /// no provider key is configured, so the loop stays testable offline).
    async fn answer(&self, conv_id: &str, text: &str) -> Result<String> {
        {
            let c = self
                .engine
                .conversations
                .get(conv_id)
                .await
                .ok_or_else(|| anyhow::anyhow!("no conversation"))?;
            c.lock().await.push(remy_core::Message::user(text));
        }
        self.sync_persist(conv_id).await?;
        // Retrieval first: relevant vault notes ground the answer whether
        // or not a provider key is configured.
        let memory = runtime::recall(&self.store, &self.cfg.vault.path, text);
        if !self.provider_configured() {
            let c = self.engine.conversations.get(conv_id).await.unwrap();
            let mut reply = format!("(offline echo) {text}");
            if !memory.trim().is_empty() {
                // Sources shown, never silently merged into the answer.
                let sources: String = memory
                    .lines()
                    .filter(|l| l.starts_with("[-memory:"))
                    .collect::<Vec<_>>()
                    .join("\n");
                reply.push_str(&format!("\nrelated notes:\n{sources}"));
            }
            c.lock()
                .await
                .push(remy_core::Message::assistant(reply.clone()));
            self.sync_persist(conv_id).await?;
            return Ok(reply);
        }
        // TUI path: drive shared turns, prompting for approvals on stdin.
        loop {
            match self.drive_turn(conv_id, &memory).await? {
                DriveOutcome::Done(s) => return Ok(s),
                DriveOutcome::Blocked(tool) => {
                    // Interactive approval on the spot (fail closed on EOF/no).
                    if let Some((id, t, a)) = self.slot.take() {
                        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
                        let mut out = tokio::io::stdout();
                        out.write_all(format!("Approve {t} {} (y/N)? ", a).as_bytes())
                            .await?;
                        out.flush().await?;
                        let mut line = BufReader::new(tokio::io::stdin()).lines();
                        let ans = line.next_line().await?.unwrap_or_default();
                        if ans.trim().eq_ignore_ascii_case("y") {
                            self.queue.approve(&id, &t, &a)?;
                            // Stash back for the driver to redeem on re-run.
                            self.slot.stash(id, t, a);
                            continue;
                        } else {
                            let _ = self.queue.deny(&id, &t, &a);
                            self.slot.clear();
                            continue; // model sees the DENIED record next turn
                        }
                    }
                    return Ok(format!("blocked: {tool}"));
                }
            }
        }
    }
}

#[async_trait::async_trait]
impl remy_tui::ChatBackend for Backend {
    async fn send_stream(&self, text: &str) -> Result<String> {
        let id = self.current_id().await;
        self.answer(&id, text).await
    }
    async fn exec_command(&self, cmd: &str) -> Result<String> {
        Ok(format!("ran {cmd}"))
    }
    async fn new_conversation(&self) -> Result<String> {
        let id = self
            .engine
            .conversations
            .create("chat", &self.cfg.main.provider, &self.cfg.main.model)
            .await;
        self.store.save_conversation(
            &id,
            "chat",
            &self.cfg.main.provider,
            &self.cfg.main.model,
            &chrono::Utc::now(),
        )?;
        *self.conv.lock().unwrap() = id.clone();
        Ok(format!("new conversation {id}"))
    }
    async fn list_conversations(&self) -> Result<String> {
        let rows = self.store.list_conversations()?;
        if rows.is_empty() {
            return Ok("no conversations".into());
        }
        let cur = self.current_id().await;
        Ok(rows
            .iter()
            .map(|(id, title, provider, model)| {
                format!(
                    "{} {title} ({provider}:{model}){mark}",
                    &id[..8.min(id.len())],
                    mark = if *id == cur { " [current]" } else { "" }
                )
            })
            .collect::<Vec<_>>()
            .join("\n"))
    }
    async fn switch(&self, id: &str) -> Result<String> {
        // Prefer a full id, accept an 8-char prefix.
        let target = self
            .store
            .list_conversations()?
            .into_iter()
            .map(|r| r.0)
            .find(|cid| cid == id || cid.starts_with(id))
            .ok_or_else(|| anyhow::anyhow!("unknown conversation {id}"))?;
        // Ensure the manager holds it (reload persisted history on demand).
        if self.engine.conversations.get(&target).await.is_none() {
            let meta = self
                .store
                .list_conversations()?
                .into_iter()
                .find(|r| r.0 == target)
                .unwrap();
            self.engine
                .conversations
                .insert(remy_core::Conversation {
                    id: target.clone(),
                    title: meta.1,
                    model: meta.3,
                    provider: meta.2,
                    messages: Vec::new(),
                    active_summary: None,
                    created_at: chrono::Utc::now(),
                    updated_at: chrono::Utc::now(),
                })
                .await;
            let n =
                runtime::load_persisted(&self.engine.conversations, &self.store, &target).await?;
            self.known.lock().unwrap().insert(target.clone(), n);
        }
        *self.conv.lock().unwrap() = target.clone();
        Ok(format!("switched to {target}"))
    }
    async fn rename(&self, title: &str) -> Result<String> {
        let id = self.current_id().await;
        if !self.engine.conversations.rename(&id, title).await {
            anyhow::bail!("unknown conversation");
        }
        self.store.rename_conversation(&id, title)?;
        Ok(format!("renamed to {title}"))
    }
    async fn delete(&self, id: &str) -> Result<String> {
        let target = self
            .store
            .list_conversations()?
            .into_iter()
            .map(|r| r.0)
            .find(|cid| cid == id || cid.starts_with(id))
            .ok_or_else(|| anyhow::anyhow!("unknown conversation {id}"))?;
        self.engine.conversations.delete(&target).await;
        self.store.delete_conversation(&target)?;
        self.known.lock().unwrap().remove(&target);
        if self.current_id().await == target {
            // Deleting the current chat never strands the UI: fresh chat.
            self.new_conversation().await?;
        }
        Ok(format!("deleted {target}"))
    }
}

/// Build the full shared backend once: store, vault index, engine,
/// restored conversations, scheduler daemon, Discord gateway, Ctrl-C
/// shutdown. The TUI and the native GUI both run on this — no second
/// agent implementation anywhere.
async fn build_backend(cfg_path: &std::path::Path) -> Result<std::sync::Arc<Backend>> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
    // Incremental vault index at startup so memory recall works in-session.
    // The vault stays the source of truth; FTS is just rebuilt.
    if !cfg.vault.path.as_os_str().is_empty() {
        if let Ok(vault) = remy_memory::Vault::open(&cfg.vault.path) {
            let mut graph = remy_memory::GraphIndex::default();
            let _ = graph.index_vault(&vault.root, &|path, title, body| {
                let _ = store.upsert_note_fts(path, title, body);
            });
        }
    }
    let engine = remy_core::Engine::new(cfg.clone());
    // Restore persisted conversations (restart recovery); else start fresh.
    let existing = store.list_conversations()?;
    let first_id = if let Some((id, title, provider, model)) = existing.into_iter().next() {
        engine
            .conversations
            .insert(remy_core::Conversation {
                id: id.clone(),
                title,
                model,
                provider,
                messages: Vec::new(),
                active_summary: None,
                created_at: chrono::Utc::now(),
                updated_at: chrono::Utc::now(),
            })
            .await;
        let n = runtime::load_persisted(&engine.conversations, &store, &id).await?;
        tracing::info!("restored {n} messages into {id}");
        id
    } else {
        let id = engine
            .conversations
            .create("chat", &cfg.main.provider, &cfg.main.model)
            .await;
        store.save_conversation(
            &id,
            "chat",
            &cfg.main.provider,
            &cfg.main.model,
            &chrono::Utc::now(),
        )?;
        id
    };
    let queue = remy_security::ApprovalQueue::new(std::time::Duration::from_secs(
        cfg.security.approval_timeout_secs,
    ));
    // Engine-owned scheduler daemon: due jobs dispatch as unattended agent
    // turns; CancelScheduled (or any later phase) stops the loop. In-flight
    // runs finish or hit their timeout; nothing outlives the engine.
    // Backend-owned background jobs, shared with the scheduler executor
    // so scheduled runs and chat turns see (and shutdown kills) the
    // same table.
    let jobs = remy_tools::terminal::Jobs::shared();
    {
        let workdir = std::env::current_dir().unwrap_or(".".into());
        let scheduler = remy_scheduler::Scheduler::new(
            std::sync::Arc::new(runtime::SqliteJobSource {
                store: store.clone(),
            }) as std::sync::Arc<dyn remy_scheduler::JobSource>,
            std::sync::Arc::new(runtime::ScheduledExecutor {
                engine: engine.clone(),
                store: store.clone(),
                queue: queue.clone(),
                cfg: cfg.clone(),
                workdir,
                jobs: Some(jobs.clone()),
            }) as std::sync::Arc<dyn remy_scheduler::JobExecutor>,
            2,
            std::time::Duration::from_secs(600),
        );
        let mut phases = engine.subscribe();
        tokio::spawn(async move {
            let (tx, rx) = tokio::sync::broadcast::channel::<()>(1);
            tokio::spawn(async move {
                while let Ok(phase) = phases.recv().await {
                    if phase >= remy_core::ShutdownPhase::CancelScheduled {
                        let _ = tx.send(());
                        break;
                    }
                }
            });
            scheduler.run(std::time::Duration::from_secs(60), rx).await;
        });
    }
    let b = std::sync::Arc::new(Backend {
        engine,
        store,
        conv: std::sync::Mutex::new(first_id),
        known: std::sync::Mutex::new(std::collections::HashMap::new()),
        queue,
        slot: std::sync::Arc::new(runtime::ApprovalSlot::default()),
        jobs,
        cfg,
        cfg_path: cfg_path.to_path_buf(),
        live: std::sync::Mutex::new(LiveOverrides::default()),
    });
    // TerminateChildren (or later): kill Remy-owned background jobs.
    // The registry is rebuilt per turn, but the job table is backend-
    // owned, so nothing escapes this hook.
    {
        let jobs = b.jobs.clone();
        let mut phases = b.engine.subscribe();
        tokio::spawn(async move {
            while let Ok(phase) = phases.recv().await {
                if phase >= remy_core::ShutdownPhase::TerminateChildren {
                    jobs.kill_all();
                    break;
                }
            }
        });
    }
    // Engine-owned Discord gateway (same runtime as the TUI): approved
    // senders get per-user conversations through the real agent loop.
    // Token comes from the environment only, never the config file.
    if b.cfg.discord.enabled {
        match std::env::var("REMY_DISCORD_TOKEN") {
            Ok(token) if !token.trim().is_empty() => {
                let gateway = remy_messaging::Gateway::new(b.cfg.discord.approved_user_ids.clone());
                let scope = remy_messaging::ChannelScope {
                    guild_channel_ids: b.cfg.discord.guild_channel_ids.clone(),
                };
                let unapproved = if b.cfg.discord.unapproved_reply.trim().is_empty() {
                    None
                } else {
                    Some(b.cfg.discord.unapproved_reply.clone())
                };
                let sink: std::sync::Arc<dyn remy_messaging::AgentSink> =
                    std::sync::Arc::new(DiscordSink {
                        backend: b.clone(),
                        users: std::sync::Mutex::new(std::collections::HashMap::new()),
                    });
                let runner = std::sync::Arc::new(remy_messaging::DiscordRunner::new(
                    gateway, sink, scope, unapproved,
                ));
                let mut phases = b.engine.subscribe();
                tokio::spawn(async move {
                    // DisconnectMessaging (or anything later) stops the gateway.
                    let stop_runner = runner.clone();
                    let stopper = tokio::spawn(async move {
                        while let Ok(phase) = phases.recv().await {
                            if phase >= remy_core::ShutdownPhase::DisconnectMessaging {
                                stop_runner.stop();
                                break;
                            }
                        }
                    });
                    let _ = runner.run_forever(&token).await;
                    stopper.abort();
                });
                tracing::info!("discord gateway started");
            }
            _ => eprintln!("discord enabled but REMY_DISCORD_TOKEN is unset; gateway not started"),
        }
    }
    // Seed the known-count for the restored conversation.
    {
        let id = b.current_id().await;
        let c = b.engine.conversations.get(&id).await.unwrap();
        let n = c.lock().await.messages.len();
        b.known.lock().unwrap().insert(id, n);
    }
    // Coordinated shutdown on Ctrl-C: stop turns, fail approvals closed.
    let engine2 = b.engine.clone();
    tokio::spawn(async move {
        let _ = tokio::signal::ctrl_c().await;
        engine2.shutdown().await;
        std::process::exit(0);
    });
    Ok(b)
}

/// First-launch naming gate for the interactive TUI. If no valid agent
/// name is configured, prompt on stdin (empty = default "Remy"). A saved
/// name is never asked for again; EOF/interruption saves nothing, so the
/// next launch asks again.
fn ensure_agent_name_interactive(cfg_path: &std::path::Path) -> Result<()> {
    use std::io::{BufRead, IsTerminal, Write};
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    if remy_core::identity::validate_agent_name(&cfg.agent_name).is_ok() {
        return Ok(());
    }
    // Piped stdin (scripts, tests): proceed with the default transiently
    // and save nothing, so a later interactive launch still onboards.
    if !std::io::stdin().is_terminal() {
        return Ok(());
    }
    println!("Welcome to Remy! What do you want to name your agent?");
    println!("(This is your assistant's own name. Empty = default \"Remy\".)");
    let stdin = std::io::stdin();
    let mut lines = stdin.lock().lines();
    loop {
        print!("Agent name [Remy]: ");
        let _ = std::io::stdout().flush();
        let raw = match lines.next() {
            Some(Ok(l)) => l,
            // EOF / error: save nothing; ask again next launch.
            _ => return Ok(()),
        };
        let raw = raw.trim();
        let raw = if raw.is_empty() { "Remy" } else { raw };
        match remy_core::identity::validate_agent_name(raw) {
            Ok(name) => {
                let mut cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
                cfg.agent_name = name.clone();
                cfg.save(cfg_path)?;
                println!("Your agent's name is {name:?}.");
                return Ok(());
            }
            Err(e) => println!("invalid name: {e:#} (max 48 chars, single line)"),
        }
    }
}

async fn chat_cmd(cfg_path: &std::path::Path) -> Result<()> {
    ensure_agent_name_interactive(cfg_path)?;
    let b = build_backend(cfg_path).await?;
    spawn_auto_check(&b.cfg);
    remy_tui::run_stdio(b.as_ref()).await
}

/// Discord -> engine sink: one persistent conversation per approved user,
/// driven through the same `answer` path as the TUI (gated tools,
/// approvals surface in the chat UI, memory recall included).
struct DiscordSink {
    backend: std::sync::Arc<Backend>,
    users: std::sync::Mutex<std::collections::HashMap<String, String>>,
}

#[async_trait::async_trait]
impl remy_messaging::AgentSink for DiscordSink {
    async fn ingest(&self, msg: remy_messaging::InboundMessage) -> Option<String> {
        let known: Option<String> = self.users.lock().unwrap().get(&msg.sender_id).cloned();
        let conv = match known {
            Some(id) => id,
            None => {
                let id = create_user_conversation(self, &msg.sender_id).await?;
                self.users
                    .lock()
                    .unwrap()
                    .insert(msg.sender_id.clone(), id.clone());
                id
            }
        };
        // Headless: never blocks on stdin; approvals surface in the TUI.
        match self.backend.answer_headless(&conv, Some(&msg.body)).await {
            Ok(reply) => Some(reply),
            Err(e) => Some(format!("error: {e:#}")),
        }
    }
}

async fn create_user_conversation(sink: &DiscordSink, user: &str) -> Option<String> {
    let id = sink
        .backend
        .engine
        .conversations
        .create(
            &format!("discord:{user}"),
            &sink.backend.cfg.main.provider,
            &sink.backend.cfg.main.model,
        )
        .await;
    if sink
        .backend
        .store
        .save_conversation(
            &id,
            &format!("discord:{user}"),
            &sink.backend.cfg.main.provider,
            &sink.backend.cfg.main.model,
            &chrono::Utc::now(),
        )
        .is_err()
    {
        return None;
    }
    Some(id)
}

/// Ensure a persisted conversation is loaded into the manager (shared by
/// TUI switch and GUI history). Returns message count.
async fn ensure_loaded(backend: &Backend, conv_id: &str) -> Result<usize> {
    if backend.engine.conversations.get(conv_id).await.is_some() {
        return Ok(backend
            .engine
            .conversations
            .get(conv_id)
            .await
            .unwrap()
            .lock()
            .await
            .messages
            .len());
    }
    let meta = backend
        .store
        .list_conversations()?
        .into_iter()
        .find(|r| r.0 == conv_id)
        .ok_or_else(|| anyhow::anyhow!("unknown conversation {conv_id}"))?;
    backend
        .engine
        .conversations
        .insert(remy_core::Conversation {
            id: conv_id.to_string(),
            title: meta.1,
            model: meta.3,
            provider: meta.2,
            messages: Vec::new(),
            active_summary: None,
            created_at: chrono::Utc::now(),
            updated_at: chrono::Utc::now(),
        })
        .await;
    let n = runtime::load_persisted(&backend.engine.conversations, &backend.store, conv_id).await?;
    backend.known.lock().unwrap().insert(conv_id.to_string(), n);
    Ok(n)
}

#[async_trait::async_trait]
impl remy_gui::GuiEngine for Backend {
    async fn convs(&self) -> Result<Vec<remy_gui::ConvView>> {
        Ok(self
            .store
            .list_conversations()?
            .into_iter()
            .map(|(id, title, provider, model)| remy_gui::ConvView {
                id,
                title,
                provider,
                model,
            })
            .collect())
    }
    async fn history(&self, id: &str) -> Result<Vec<remy_gui::MsgView>> {
        ensure_loaded(self, id).await?;
        let c = self.engine.conversations.get(id).await.unwrap();
        let g = c.lock().await;
        Ok(g.messages
            .iter()
            .map(|m| {
                let role = match m.role {
                    remy_core::Role::System => "system",
                    remy_core::Role::User => "user",
                    remy_core::Role::Assistant => "assistant",
                    remy_core::Role::Tool => "tool",
                };
                let text = match m.role {
                    remy_core::Role::Tool => format!(
                        "[{}] {}",
                        m.tool_name.as_deref().unwrap_or("tool"),
                        m.content
                    ),
                    _ => m.content.clone(),
                };
                remy_gui::MsgView {
                    role: role.into(),
                    text,
                }
            })
            .collect())
    }
    async fn send(&self, conv: Option<String>, text: Option<String>) -> Result<String> {
        let id = match conv {
            Some(c) => {
                ensure_loaded(self, &c).await?;
                *self.conv.lock().unwrap() = c.clone();
                c
            }
            None => self.current_id().await,
        };
        self.answer_headless(&id, text.as_deref()).await
    }
    async fn approvals(&self) -> Result<Vec<remy_gui::ApprovalView>> {
        Ok(self
            .queue
            .pending_list()
            .into_iter()
            .map(|p| remy_gui::ApprovalView {
                id: p.id,
                tool: p.tool.clone(),
                args: p.args.to_string(),
                target: p.target,
            })
            .collect())
    }
    async fn approve(&self, id: &str) -> Result<()> {
        let p = self
            .queue
            .pending_list()
            .into_iter()
            .find(|p| p.id == id)
            .ok_or_else(|| anyhow::anyhow!("approval {id} no longer pending"))?;
        self.queue.approve(&p.id, &p.tool, &p.args)?;
        Ok(())
    }
    async fn deny(&self, id: &str) -> Result<()> {
        let p = self
            .queue
            .pending_list()
            .into_iter()
            .find(|p| p.id == id)
            .ok_or_else(|| anyhow::anyhow!("approval {id} no longer pending"))?;
        self.queue.deny(&p.id, &p.tool, &p.args)?;
        Ok(())
    }
    async fn new_conv(&self) -> Result<String> {
        let (provider, model) = match &self.live.lock().unwrap().model.clone() {
            Some((p, m)) => (p.clone(), m.clone()),
            None => (self.cfg.main.provider.clone(), self.cfg.main.model.clone()),
        };
        let id = self
            .engine
            .conversations
            .create("chat", &provider, &model)
            .await;
        self.store
            .save_conversation(&id, "chat", &provider, &model, &chrono::Utc::now())?;
        *self.conv.lock().unwrap() = id.clone();
        Ok(id)
    }
    async fn delete_conv(&self, id: &str) -> Result<()> {
        self.engine.conversations.delete(id).await;
        self.store.delete_conversation(id)?;
        self.known.lock().unwrap().remove(id);
        if self.current_id().await == id {
            self.new_conv().await?;
        }
        Ok(())
    }
    async fn rename_conv(&self, id: &str, title: &str) -> Result<()> {
        if !self.engine.conversations.rename(id, title).await {
            ensure_loaded(self, id).await?;
            if !self.engine.conversations.rename(id, title).await {
                anyhow::bail!("unknown conversation");
            }
        }
        self.store.rename_conversation(id, title)?;
        Ok(())
    }
    async fn status(&self) -> Result<remy_gui::StatusView> {
        let live = self.live.lock().unwrap();
        let (provider, model) = match &live.model {
            Some((p, m)) => (p.clone(), m.clone()),
            None => (self.cfg.main.provider.clone(), self.cfg.main.model.clone()),
        };
        let compression = live
            .compression_enabled
            .unwrap_or(self.cfg.compression_ctl.enabled);
        drop(live);
        let (update_latest, update_available) =
            match remy_update::read_status(&remy_update::status_path(&crate::data_dir())) {
                Some(st) => (
                    st.latest_tag
                        .or(st.latest_sha)
                        .unwrap_or_else(|| "never checked".into()),
                    st.update_available,
                ),
                None => ("never checked".into(), false),
            };
        // Channel may change under us via CLI: read the file, not the cache.
        let channel = remy_core::RemyConfig::load(&self.cfg_path)
            .map(|c| c.update.channel)
            .unwrap_or_else(|_| self.cfg.update.channel.clone());
        Ok(remy_gui::StatusView {
            provider,
            model,
            compression,
            threshold_tokens: self.cfg.compression_ctl.threshold_tokens,
            update: crate::update_status(),
            update_channel: channel,
            update_latest,
            update_available,
        })
    }
    async fn update_channel(&self) -> Result<String> {
        Ok(remy_core::RemyConfig::load(&self.cfg_path)
            .map(|c| c.update.channel)
            .unwrap_or_else(|_| self.cfg.update.channel.clone()))
    }
    async fn set_update_channel(&self, channel: &str, confirm: bool) -> Result<String> {
        let next = remy_update::Channel::parse(channel)?;
        let mut cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        let cur = remy_update::Channel::parse(&cfg.update.channel)
            .unwrap_or(remy_update::Channel::Stable);
        let inst = crate::installed_version();
        let (downgrade, report) =
            crate::describe_channel_switch(&cfg.update.repo, cur, next, &inst).await;
        if downgrade && !confirm {
            anyhow::bail!("DOWNGRADE_CONFIRM:{report}");
        }
        cfg.update.channel = next.as_str().into();
        cfg.save(&self.cfg_path)?;
        Ok(format!(
            "{report}\nchannel: {} -> {} (installed version unchanged: {})",
            cur.as_str(),
            next.as_str(),
            inst
        ))
    }
    async fn update_check(&self) -> Result<String> {
        let cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        let channel = remy_update::Channel::parse(&cfg.update.channel)
            .unwrap_or(remy_update::Channel::Stable);
        let inst = crate::installed_version();
        let (latest_tag, latest_sha, available, summary) = match channel {
            remy_update::Channel::Stable => {
                let r = remy_update::check(&crate::api_base(), &cfg.update.repo, channel, &inst)
                    .await?;
                let s = match &r.latest {
                    Some(l) if r.update_available => {
                        format!("stable update: {} -> {} ({})", inst, l.tag, l.published_at)
                    }
                    Some(l) => format!("stable up to date at {}", l.tag),
                    None => "stable: no releases found".into(),
                };
                (r.latest.map(|l| l.tag), None, r.update_available, s)
            }
            remy_update::Channel::Nightly => {
                let n = remy_update::nightly::check(
                    &crate::api_base(),
                    &cfg.update.repo,
                    &remy_update::build_commit_sha(),
                )
                .await?;
                let s = if n.update_available {
                    format!(
                        "nightly update available: installed {} — HEAD {}",
                        inst,
                        n.commit.display()
                    )
                } else {
                    format!("nightly up to date at {}", n.commit.display())
                };
                (None, Some(n.commit.sha), n.update_available, s)
            }
        };
        remy_update::write_status(
            &remy_update::status_path(&crate::data_dir()),
            &remy_update::UpdateStatus {
                current: inst.to_string(),
                channel,
                latest_tag,
                latest_sha,
                update_available: available,
                last_check: chrono::Utc::now().to_rfc3339(),
                last_result: summary.clone(),
            },
        )?;
        Ok(summary)
    }
    async fn set_compression(&self, on: bool) -> Result<()> {
        self.live.lock().unwrap().compression_enabled = Some(on);
        let mut cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        cfg.compression_ctl.enabled = on;
        cfg.save(&self.cfg_path)?;
        Ok(())
    }
    async fn set_model(&self, provider: &str, model: &str) -> Result<()> {
        self.live.lock().unwrap().model = Some((provider.into(), model.into()));
        let mut cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        cfg.main.provider = provider.into();
        cfg.main.model = model.into();
        cfg.save(&self.cfg_path)?;
        Ok(())
    }
    async fn dashboard(
        &self,
        metric: &str,
        from: Option<String>,
        to: Option<String>,
    ) -> Result<remy_gui::DashboardView> {
        // Real persisted usage_events; empty -> zeroed view.
        let days = self.store.usage_by_day(from.as_deref(), to.as_deref())?;
        let (tokens, cents, reqs) = self.store.usage_totals()?;
        // Heatmap for the selected metric.
        let heatmap: Vec<(String, i64)> = days
            .iter()
            .map(|(d, t, c, n)| {
                let v = match metric {
                    "tokens" => *t,
                    "cost" => *c,
                    _ => *n,
                };
                (d.clone(), v)
            })
            .collect();
        let series: Vec<(String, i64, i64)> = days
            .iter()
            .map(|(d, t, c, _)| (d.clone(), *t, *c))
            .collect();
        // by_model from usage_events would need a new query; derive from
        // totals with provider/model breakdown via list is out of scope —
        // report the configured default as the single known entry when
        // requests exist (never fabricated when empty).
        let by_model = if reqs == 0 {
            vec![]
        } else {
            vec![(
                format!("{}/{}", self.cfg.main.provider, self.cfg.main.model),
                tokens,
            )]
        };
        Ok(remy_gui::DashboardView {
            tokens,
            cost_cents: cents,
            cost_estimated: true,
            requests: reqs as usize,
            avg_latency_ms: 0,
            by_model,
            heatmap,
            series,
        })
    }
    async fn orch_settings(&self) -> Result<remy_gui::OrchSettings> {
        let cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        Ok(remy_gui::OrchSettings {
            orchestration_enabled: cfg.orchestration.enabled,
            auto_routing: cfg.routing.auto_routing,
            max_parallel: cfg.orchestration.max_parallel,
            run_budget_cents: cfg.budgets.run_max_cents,
            conversation_budget_cents: cfg.budgets.conversation_max_cents,
            learning_enabled: cfg.learning.enabled,
        })
    }
    async fn set_orchestration(&self, on: bool) -> Result<()> {
        let mut cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        cfg.orchestration.enabled = on;
        cfg.save(&self.cfg_path)?;
        Ok(())
    }
    async fn set_routing(&self, on: bool) -> Result<()> {
        let mut cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        cfg.routing.auto_routing = on;
        cfg.save(&self.cfg_path)?;
        Ok(())
    }
    async fn agent_name(&self) -> Result<String> {
        // Raw configured value: empty means onboarding never completed.
        // Re-read the file so a rename via CLI shows up immediately.
        Ok(remy_core::RemyConfig::load(&self.cfg_path)
            .map(|c| c.agent_name)
            .unwrap_or_default())
    }
    async fn set_agent_name(&self, name: &str) -> Result<()> {
        let validated = remy_core::identity::validate_agent_name(name)?;
        let mut cfg = remy_core::RemyConfig::load(&self.cfg_path).unwrap_or_default();
        cfg.agent_name = validated;
        cfg.save(&self.cfg_path)?;
        Ok(())
    }
}

fn identity_cmd(cfg_path: &std::path::Path, name: Option<&str>) -> Result<()> {
    let mut cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    match name {
        None => {
            let effective = remy_core::identity::effective_name(&cfg.agent_name);
            println!("agent name: {effective:?}");
            // Deterministic proof of the wiring: the exact identity block
            // the running agent receives on every provider request.
            println!("--- system identity block ---");
            println!("{}", remy_core::identity::primary_system_prompt(&effective));
        }
        Some(raw) => {
            let validated = remy_core::identity::validate_agent_name(raw)?;
            cfg.agent_name = validated.clone();
            cfg.save(cfg_path)?;
            println!("agent name set to {validated:?} (applies to future conversations; history untouched)");
        }
    }
    Ok(())
}

fn installed_version() -> semver::Version {
    env!("CARGO_PKG_VERSION")
        .parse()
        .unwrap_or_else(|_| semver::Version::new(0, 1, 0))
}

fn api_base() -> String {
    std::env::var("REMY_UPDATE_API_BASE").unwrap_or_else(|_| remy_update::DEFAULT_API_BASE.into())
}

/// y/N prompt. `--yes` bypasses; non-interactive stdin refuses.
fn confirm(prompt: &str, yes: bool) -> bool {
    if yes {
        return true;
    }
    use std::io::{IsTerminal, Write};
    if !std::io::stdin().is_terminal() {
        eprintln!("{prompt} [non-interactive: pass --yes to confirm]");
        return false;
    }
    eprint!("{prompt} [y/N]: ");
    let _ = std::io::stderr().flush();
    let mut line = String::new();
    if std::io::stdin().read_line(&mut line).is_err() {
        return false;
    }
    matches!(line.trim().to_ascii_lowercase().as_str(), "y" | "yes")
}

fn find_git_root() -> Option<PathBuf> {
    let mut dir = std::env::current_dir().ok()?;
    loop {
        if dir.join(".git").exists() {
            return Some(dir);
        }
        if !dir.pop() {
            return None;
        }
    }
}

async fn update_cmd(cfg_path: &std::path::Path, op: UpdateOp) -> Result<()> {
    match op {
        UpdateOp::Channel { name, yes } => update_channel_cmd(cfg_path, name, yes).await,
        UpdateOp::Check => update_check_cmd(cfg_path).await,
        UpdateOp::Install { version, yes } => update_install_cmd(cfg_path, version, yes).await,
        UpdateOp::Status => update_status_cmd(cfg_path),
        UpdateOp::Rollback => update_rollback_cmd(),
        UpdateOp::Repair => update_repair_cmd(),
    }
}

async fn update_channel_cmd(
    cfg_path: &std::path::Path,
    name: Option<String>,
    yes: bool,
) -> Result<()> {
    let mut cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let cur =
        remy_update::Channel::parse(&cfg.update.channel).unwrap_or(remy_update::Channel::Stable);
    let Some(name) = name else {
        println!("channel: {} (repo {})", cur.as_str(), cfg.update.repo);
        return Ok(());
    };
    let next = remy_update::Channel::parse(&name)?;
    if next == cur {
        println!("already on {}", cur.as_str());
        return Ok(());
    }
    // Show the version transition BEFORE switching: the switch itself
    // changes nothing installed, but the next `install` follows the new
    // channel — a downgrade there must be a conscious choice.
    let inst = installed_version();
    let (downgrade, report) = describe_channel_switch(&cfg.update.repo, cur, next, &inst).await;
    println!("{report}");
    if downgrade && !confirm("switch channel anyway (next install would DOWNGRADE)?", yes) {
        println!("not switched");
        return Ok(());
    }
    cfg.update.channel = next.as_str().into();
    cfg.save(cfg_path)?;
    println!(
        "channel: {} -> {} (installed version unchanged: {})",
        cur.as_str(),
        next.as_str(),
        inst
    );
    Ok(())
}

/// Assess a channel switch without changing anything. Returns
/// (would_downgrade, human-readable report). Shared by CLI and GUI.
async fn describe_channel_switch(
    repo: &str,
    cur: remy_update::Channel,
    next: remy_update::Channel,
    inst: &semver::Version,
) -> (bool, String) {
    if next == cur {
        return (false, format!("already on {}", cur.as_str()));
    }
    match next {
        remy_update::Channel::Stable => {
            match remy_update::check(&api_base(), repo, next, inst).await {
                Ok(r) => {
                    let t = r
                        .latest
                        .as_ref()
                        .map(|l| remy_update::base_transition(inst, &l.version));
                    match (r.update_available, r.latest.as_ref(), t) {
                        (true, Some(l), Some(remy_update::Transition::Downgrade)) => (
                            true,
                            format!("installed {inst} — stable latest is {} (DOWNGRADE on next install)", l.tag),
                        ),
                        (true, Some(l), _) => (
                            false,
                            format!("installed {inst} — stable latest is {} (upgrade on next install)", l.tag),
                        ),
                        _ => (false, format!("installed {inst} — stable has nothing newer")),
                    }
                }
                Err(e) => (
                    false,
                    format!("warning: could not check stable ({e:#}); switching blind"),
                ),
            }
        }
        remy_update::Channel::Nightly => {
            // Cross-line move: not a downgrade (no version ordering
            // across lines), but explicit about what changes.
            match remy_update::nightly::check(&api_base(), repo, &remy_update::build_commit_sha()).await {
                Ok(n) => (
                    false,
                    format!(
                        "installed {inst} (stable line) — nightly HEAD is {}\nnightly builds may contain regressions or incomplete features",
                        n.commit.display()
                    ),
                ),
                Err(e) => (false, format!("warning: could not check nightly ({e:#}); switching blind")),
            }
        }
    }
}

async fn update_check_cmd(cfg_path: &std::path::Path) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let channel =
        remy_update::Channel::parse(&cfg.update.channel).unwrap_or(remy_update::Channel::Stable);
    let inst = installed_version();
    let (latest_tag, latest_sha, available, summary) = match channel {
        remy_update::Channel::Stable => {
            let r = remy_update::check(&api_base(), &cfg.update.repo, channel, &inst).await?;
            let tag = r.latest.as_ref().map(|l| l.tag.clone());
            let s = match &r.latest {
                Some(l) if r.update_available => {
                    format!("stable update: {} -> {} ({})", inst, l.tag, l.published_at)
                }
                Some(l) => format!("stable up to date at {}", l.tag),
                None => "stable: no releases found".into(),
            };
            (tag, None, r.update_available, s)
        }
        remy_update::Channel::Nightly => {
            let n = remy_update::nightly::check(
                &api_base(),
                &cfg.update.repo,
                &remy_update::build_commit_sha(),
            )
            .await?;
            let s = if n.update_available {
                format!(
                    "nightly update available: installed {} — HEAD {}",
                    inst,
                    n.commit.display()
                )
            } else {
                format!("nightly up to date at {}", n.commit.display())
            };
            (None, Some(n.commit.sha.clone()), n.update_available, s)
        }
    };
    println!("{summary}");
    remy_update::write_status(
        &remy_update::status_path(&data_dir()),
        &remy_update::UpdateStatus {
            current: inst.to_string(),
            channel,
            latest_tag,
            latest_sha,
            update_available: available,
            last_check: chrono::Utc::now().to_rfc3339(),
            last_result: summary,
        },
    )?;
    Ok(())
}

async fn update_install_cmd(
    cfg_path: &std::path::Path,
    version: Option<String>,
    yes: bool,
) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let channel =
        remy_update::Channel::parse(&cfg.update.channel).unwrap_or(remy_update::Channel::Stable);
    let inst = installed_version();
    match channel {
        remy_update::Channel::Stable => {
            let rel = match version {
                Some(v) => {
                    remy_update::find_tagged_release(&api_base(), &cfg.update.repo, channel, &v)
                        .await?
                }
                None => remy_update::check(&api_base(), &cfg.update.repo, channel, &inst)
                    .await?
                    .latest
                    .ok_or_else(|| anyhow::anyhow!("no stable releases found"))?,
            };
            let t = remy_update::base_transition(&inst, &rel.version);
            println!(
                "stable release {} (published {})",
                rel.tag, rel.published_at
            );
            if !rel.notes.trim().is_empty() {
                let notes: String = rel.notes.chars().take(800).collect();
                println!("release notes (truncated):\n{notes}");
            }
            match t {
                remy_update::Transition::UpToDate => {
                    println!("already on {}", inst);
                    return Ok(());
                }
                remy_update::Transition::Upgrade => {
                    if !confirm(&format!("install stable {} over {}?", rel.tag, inst), yes) {
                        println!("not installed");
                        return Ok(());
                    }
                }
                remy_update::Transition::Downgrade => {
                    println!("WARNING: this DOWNGrades {inst} -> {}", rel.version);
                    if !confirm("downgrade anyway?", yes) {
                        println!("not installed");
                        return Ok(());
                    }
                }
            }
            let dest = std::env::current_exe().context("locate running binary")?;
            let backups = backups_dir();
            let rep = remy_update::install_release_keep_backup(&rel, &dest, &rel.version, &backups)
                .await?;
            refresh_manifest_after_install(
                &rel.version.to_string(),
                "stable",
                Some(rel.tag.clone()),
                &remy_update::build_commit_sha(),
            );
            println!(
                "installed {} -> {} (rolled_back={}; previous kept in {})",
                dest.display(),
                rep.installed_version,
                rep.rolled_back,
                backups.display()
            );
        }
        remy_update::Channel::Nightly => {
            // Resolve the exact commit first (default: checked HEAD), show
            // SHA/date/message, then build that commit from source.
            let n = remy_update::nightly::check(
                &api_base(),
                &cfg.update.repo,
                &remy_update::build_commit_sha(),
            )
            .await?;
            let target_sha = version.clone().unwrap_or(n.commit.sha.clone());
            println!(
                "nightly commit {} ({})",
                &target_sha[..7.min(target_sha.len())],
                n.commit.date
            );
            println!("message: {}", n.commit.message.lines().next().unwrap_or(""));
            println!("WARNING: nightly builds may contain regressions or incomplete features");
            let Some(root) = find_git_root() else {
                println!(
                    "{}",
                    remy_update::nightly::source_build_instructions(&n.commit, &cfg.update.repo)
                );
                return Ok(());
            };
            let commit = remy_update::nightly::NightlyCommit {
                sha: target_sha,
                ..n.commit
            };
            if !confirm(
                &format!(
                    "build {} from source in {}?",
                    commit.short_sha(),
                    root.display()
                ),
                yes,
            ) {
                println!("not installed");
                return Ok(());
            }
            let label = remy_update::nightly::install_commit(&root, &commit, &inst)?;
            refresh_manifest_after_install(&label, "nightly", None, &commit.sha);
            println!("nightly installed: {label} (rebuild `cargo build --release --bin remy` already ran; restart remy to use it)");
        }
    }
    Ok(())
}

/// Best-effort manifest refresh after an install. Only applies in home
/// mode (no manifest = legacy checkout, nothing to update). A write
/// failure warns but never fails the install itself.
fn refresh_manifest_after_install(version: &str, channel: &str, tag: Option<String>, commit: &str) {
    let Some(root) = install_home() else {
        return;
    };
    let mut m = match remy_update::home::InstallManifest::read(&root) {
        Ok(m) => m,
        Err(e) => {
            eprintln!("warning: cannot read manifest (leaving it unchanged): {e:#}");
            return;
        }
    };
    m.version = version.into();
    m.channel = channel.into();
    m.tag = tag;
    m.commit = commit.into();
    if let Err(e) = m.write(&root) {
        eprintln!("warning: cannot update manifest: {e:#}");
    }
}

fn version_cmd() -> Result<()> {
    println!("remy {}", env!("CARGO_PKG_VERSION"));
    let cfg_path = config_path(None);
    let cfg = remy_core::RemyConfig::load(&cfg_path).unwrap_or_default();
    println!("channel: {} (repo {})", cfg.update.channel, cfg.update.repo);
    println!("commit: {}", remy_update::build_commit_sha());
    println!("target: {}", remy_update::current_target());
    match install_home() {
        Some(root) => {
            println!("install: {} (self-contained)", root.display());
            match remy_update::home::InstallManifest::read(&root) {
                Ok(m) => println!(
                    "manifest: {} {} tag={} commit={} installed_at={}",
                    m.version,
                    m.channel,
                    m.tag.as_deref().unwrap_or("-"),
                    if m.commit.is_empty() {
                        "-".to_string()
                    } else {
                        m.commit.clone()
                    },
                    m.installed_at
                ),
                Err(e) => println!("manifest: unreadable ({e:#})"),
            }
        }
        None => println!("install: source checkout (no ~/remy manifest)"),
    }
    Ok(())
}

fn update_rollback_cmd() -> Result<()> {
    let dest = std::env::current_exe().context("locate running binary")?;
    let backups = backups_dir();
    let line = remy_update::home::rollback_binary(&dest, &backups)?;
    println!("rolled back to: {line}");
    println!(
        "restart remy to run the restored binary (the replaced one was kept in {})",
        backups.display()
    );
    Ok(())
}

fn update_repair_cmd() -> Result<()> {
    // Recreate missing directories; never delete or modify user data.
    if let Some(root) = install_home() {
        let layout = remy_update::home::HomeLayout::new(&root);
        layout.ensure()?;
        println!("directories ok under {}", root.display());
        match remy_update::home::InstallManifest::read(&root) {
            Ok(m) => println!("manifest ok: {} {} ({})", m.version, m.channel, m.target),
            Err(e) => println!("manifest PROBLEM: {e:#}"),
        }
    } else {
        std::fs::create_dir_all(data_dir())?;
        std::fs::create_dir_all(backups_dir())?;
        println!("directories ok (legacy layout; no manifest)");
    }
    // The binary must at least answer --version.
    let exe = std::env::current_exe().context("locate running binary")?;
    let out = std::process::Command::new(&exe)
        .arg("--version")
        .output()
        .context("run --version")?;
    if out.status.success() {
        println!("binary ok: {}", String::from_utf8_lossy(&out.stdout).trim());
    } else {
        anyhow::bail!("binary health check failed (exit {})", out.status);
    }
    println!("repair done (user data untouched)");
    Ok(())
}

fn update_status_cmd(cfg_path: &std::path::Path) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    println!(
        "installed: {} (commit {})",
        installed_version(),
        remy_update::build_commit_sha()
    );
    println!("channel: {} (repo {})", cfg.update.channel, cfg.update.repo);
    println!(
        "automatic: check={} install={}",
        cfg.update.auto_check, cfg.update.auto_install
    );
    match remy_update::read_status(&remy_update::status_path(&data_dir())) {
        Some(st) => {
            let latest = st
                .latest_tag
                .or(st.latest_sha)
                .unwrap_or_else(|| "none".into());
            println!("latest: {latest} (checked {})", st.last_check);
            println!("update available: {}", st.update_available);
            println!("last result: {}", st.last_result);
        }
        None => println!("latest: never checked (run `remy update check`)"),
    }
    Ok(())
}

/// Background auto-check on chat/gui startup: at most once per 24h, check
/// only. Auto-install (opt-in) applies stable upgrades after a fresh check.
fn spawn_auto_check(cfg: &remy_core::RemyConfig) {
    if !cfg.update.auto_check {
        return;
    }
    let path = remy_update::status_path(&data_dir());
    if let Some(st) = remy_update::read_status(&path) {
        if let Ok(t) = chrono::DateTime::parse_from_rfc3339(&st.last_check) {
            if (chrono::Utc::now() - t.with_timezone(&chrono::Utc)).num_hours() < 24 {
                return;
            }
        }
    }
    let channel =
        remy_update::Channel::parse(&cfg.update.channel).unwrap_or(remy_update::Channel::Stable);
    let repo = cfg.update.repo.clone();
    let auto_install = cfg.update.auto_install;
    tokio::spawn(async move {
        let inst = installed_version();
        let base = api_base();
        let res: anyhow::Result<(Option<String>, Option<String>, bool, String)> = async {
            match channel {
                remy_update::Channel::Stable => {
                    let r = remy_update::check(&base, &repo, channel, &inst).await?;
                    let s = match &r.latest {
                        Some(l) if r.update_available => {
                            format!("stable update: {} -> {}", inst, l.tag)
                        }
                        Some(l) => format!("stable up to date at {}", l.tag),
                        None => "stable: no releases".into(),
                    };
                    Ok((r.latest.map(|l| l.tag), None, r.update_available, s))
                }
                remy_update::Channel::Nightly => {
                    let n =
                        remy_update::nightly::check(&base, &repo, &remy_update::build_commit_sha())
                            .await?;
                    let s = format!("nightly HEAD {}", n.commit.display());
                    Ok((None, Some(n.commit.sha), n.update_available, s))
                }
            }
        }
        .await;
        if let Ok((tag, sha, avail, summary)) = res {
            let _ = remy_update::write_status(
                &path,
                &remy_update::UpdateStatus {
                    current: inst.to_string(),
                    channel,
                    latest_tag: tag.clone(),
                    latest_sha: sha,
                    update_available: avail,
                    last_check: chrono::Utc::now().to_rfc3339(),
                    last_result: summary,
                },
            );
            // Opt-in only, stable upgrades only, verified + rollback.
            if auto_install && avail && channel == remy_update::Channel::Stable {
                if let Ok(r) = remy_update::check(&base, &repo, channel, &inst).await {
                    if let Some(l) = r.latest {
                        if remy_update::base_transition(&inst, &l.version)
                            == remy_update::Transition::Upgrade
                        {
                            if let Ok(dest) = std::env::current_exe() {
                                let _ = remy_update::install_release(&l, &dest, &l.version).await;
                            }
                        }
                    }
                }
            }
        }
    });
}

/// Update status line for GUI/doctor: last persisted check, or a default.
fn update_status() -> String {
    match remy_update::read_status(&remy_update::status_path(&data_dir())) {
        Some(st) => {
            let latest = st
                .latest_tag
                .or(st.latest_sha)
                .unwrap_or_else(|| "?".into());
            if st.update_available {
                format!(
                    "{} update available: {} (checked {})",
                    st.channel.as_str(),
                    latest,
                    st.last_check
                )
            } else {
                format!("up to date ({}, checked {})", latest, st.last_check)
            }
        }
        None => "not checked".into(),
    }
}

async fn gui_cmd(cfg_path: &std::path::Path) -> Result<()> {
    // Same backend (engine, store, queue, providers) as `remy chat` — the
    // native window is a second view, not a second agent.
    let b = build_backend(cfg_path).await?;
    spawn_auto_check(&b.cfg);
    let engine: std::sync::Arc<dyn remy_gui::GuiEngine> = b;
    remy_gui::display::run(engine)?;
    Ok(())
}

async fn doctor(cfg_path: &std::path::Path) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    println!("config: {}", cfg_path.display());
    println!(
        "agent: {:?}",
        remy_core::identity::effective_name(&cfg.agent_name)
    );
    for w in cfg.validate_compression() {
        println!("WARN compression: {w}");
    }
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3")).context("open store")?;
    let (i, o) = store.total_usage().unwrap_or((0, 0));
    println!("store ok; lifetime tokens in={i} out={o}");
    if cfg.vault.path.as_os_str().is_empty() {
        println!("vault: not configured (run `remy setup`)");
    } else {
        match remy_memory::Vault::open(&cfg.vault.path) {
            Ok(_) => println!("vault ok: {}", cfg.vault.path.display()),
            Err(e) => println!("vault PROBLEM: {e:#}"),
        }
    }
    let ep = runtime::endpoint_for(&cfg.main, &cfg);
    for e in remy_providers::validate_endpoint("main", &ep) {
        println!("provider config PROBLEM: {e}");
    }
    match ep.test_connection().await {
        Ok(ok) => println!("provider: {ok}"),
        Err(e) => println!("provider: {e:#}"),
    }
    if cfg.discord.enabled {
        let n = cfg.discord.approved_user_ids.len();
        let token_set = std::env::var("REMY_DISCORD_TOKEN")
            .map(|t| !t.trim().is_empty())
            .unwrap_or(false);
        println!("discord: enabled, {n} approved user(s), guild channels: {}, token present: {token_set}",
            cfg.discord.guild_channel_ids.len());
    } else {
        println!("discord: disabled");
    }
    println!(
        "updates: channel={} repo={} auto_check={} auto_install={} [{}]",
        cfg.update.channel,
        cfg.update.repo,
        cfg.update.auto_check,
        cfg.update.auto_install,
        update_status()
    );
    if let Some(fb) = runtime::fallback_for(&cfg.main, &cfg) {
        for e in remy_providers::validate_endpoint("fallback", &fb) {
            println!("fallback config PROBLEM: {e}");
        }
        match fb.test_connection().await {
            Ok(ok) => println!("fallback: {ok}"),
            Err(e) => println!("fallback: {e:#}"),
        }
    }
    println!("doctor done");
    Ok(())
}

fn usage_cmd(cfg_path: &std::path::Path) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let c = &cfg.compression_ctl;
    println!("compression: enabled={} threshold={} warning={} target={} protected_recent={} reserve={} model={}:{}",
        c.enabled, c.threshold_tokens, c.warning_tokens, c.target_tokens,
        c.protected_recent, c.reserve_output, cfg.compression.provider, cfg.compression.model);
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
    let (i, o) = store.total_usage()?;
    println!("lifetime tokens: in={i} out={o}");
    Ok(())
}

fn memory_cmd(cfg_path: &std::path::Path, op: MemoryOp) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
    match op {
        MemoryOp::Search { query } => {
            // Index-then-search so the command works standalone: the vault
            // is the source of truth, the FTS table is just rebuilt.
            if !cfg.vault.path.as_os_str().is_empty() {
                if let Ok(vault) = remy_memory::Vault::open(&cfg.vault.path) {
                    let mut graph = remy_memory::GraphIndex::default();
                    let _ = graph.index_vault(&vault.root, &|path, title, body| {
                        let _ = store.upsert_note_fts(path, title, body);
                    });
                }
            }
            let hits = store.search_notes(&query, 20)?;
            if hits.is_empty() {
                println!("no notes match {query:?}");
            }
            for (p, t) in hits {
                println!("{t} — {p}");
            }
        }
        MemoryOp::Maintain => {
            // Review-only pass: report duplicate candidates, orphans, and
            // oversized notes. Nothing is rewritten without the user.
            if cfg.vault.path.as_os_str().is_empty() {
                anyhow::bail!("no vault configured (run `remy setup`)");
            }
            let vault = remy_memory::Vault::open(&cfg.vault.path)?;
            let mut graph = remy_memory::GraphIndex::default();
            let _ = graph.index_vault(&vault.root, &|_, _, _| {});
            // Collect bodies directly (index_vault's callback is read-only).
            let mut bodies = std::collections::HashMap::new();
            for meta in graph.notes.values() {
                if let Ok(body) = std::fs::read_to_string(&meta.path) {
                    let _ = store.upsert_note_fts(&meta.path.to_string_lossy(), &meta.title, &body);
                    bodies.insert(meta.path.clone(), body);
                }
            }
            let paths: Vec<std::path::PathBuf> = bodies.keys().cloned().collect();
            let mut dupes = 0;
            for w in paths.windows(2) {
                if let Some(c) = remy_memory::propose_merge(&[w[0].clone(), w[1].clone()], &bodies)
                {
                    dupes += 1;
                    println!("duplicate candidate: {}", c.preview);
                }
            }
            // Adjacent-pair scan is O(n); full pairwise is opt-in later.
            let orphans = graph.orphans();
            for o in &orphans {
                println!("orphan (unlinked): {}", o.display());
            }
            println!(
                "maintain: {} notes, {dupes} duplicate candidates, {} orphans. Review only — no writes made.",
                bodies.len(),
                orphans.len()
            );
        }
        MemoryOp::Stats => {
            println!("vault: {}", cfg.vault.path.display());
        }
    }
    Ok(())
}

fn skills_cmd(op: SkillOp) -> Result<()> {
    let mut m = remy_skills::SkillManager::new(vec![data_dir().join("skills")]);
    let n = m.discover().unwrap_or(0);
    match op {
        SkillOp::List => {
            println!("{n} skills:\n{}", m.catalog());
        }
        SkillOp::Load { name } => {
            println!("{}", m.activate(&name)?);
        }
        SkillOp::Create { name } => {
            m.create(
                &name,
                "describe when to use",
                "# Skill\n",
                &data_dir().join("skills"),
            )?;
            println!("created {name}");
        }
    }
    Ok(())
}

async fn jobs_cmd(cfg_path: &std::path::Path, op: JobOp) -> Result<()> {
    // Jobs persist in SQLite so they survive restarts (recovery).
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    match op {
        JobOp::List => {
            let jobs = store.list_jobs()?;
            if jobs.is_empty() {
                println!("no jobs");
            }
            for (id, name, schedule, _task, enabled, last) in jobs {
                println!("{id} {name} [{schedule}] enabled={enabled} last={last:?}");
            }
        }
        JobOp::Add {
            name,
            schedule,
            task,
        } => {
            remy_scheduler::validate_schedule(&schedule)?;
            let id = uuid::Uuid::new_v4().to_string();
            store.insert_job(&id, &name, &schedule, &task)?;
            println!("added {id}");
        }
        JobOp::Remove { id } => {
            let target = store
                .list_jobs()?
                .into_iter()
                .map(|j| j.0)
                .find(|jid| jid == &id || jid.starts_with(&id))
                .ok_or_else(|| anyhow::anyhow!("unknown job {id}"))?;
            store.remove_job(&target)?;
            println!("removed {target}");
        }
        JobOp::Run { id } => {
            let target = store
                .list_jobs_full()?
                .into_iter()
                .find(|j| j.0 == id || j.0.starts_with(&id))
                .ok_or_else(|| anyhow::anyhow!("unknown job {id}"))?;
            // Real unattended execution: the engine runs the task text as an
            // agent turn; protected actions are denied-and-recorded.
            let engine = remy_core::Engine::new(cfg.clone());
            let queue = remy_security::ApprovalQueue::new(std::time::Duration::from_secs(
                cfg.security.approval_timeout_secs,
            ));
            let exe = runtime::ScheduledExecutor {
                engine,
                store: store.clone(),
                queue,
                cfg,
                workdir: std::env::current_dir().unwrap_or(".".into()),
                jobs: None,
            };
            let job = remy_scheduler::StoredJob {
                id: target.0.clone(),
                name: target.1.clone(),
                schedule: target.2.clone(),
                task: target.3.clone(),
                enabled: target.4,
                last_status: target.5.unwrap_or_else(|| "never".into()),
                last_at: target.6,
            };
            let outcome = exe.execute(&job).await;
            store.set_job_run(&target.0, &outcome)?;
            println!("job {}: {outcome}", target.1);
        }
        JobOp::Enable { id } => {
            let target = find_job(&store, &id)?;
            store.set_job_enabled(&target, true)?;
            println!("enabled {target}");
        }
        JobOp::Disable { id } => {
            let target = find_job(&store, &id)?;
            store.set_job_enabled(&target, false)?;
            println!("disabled {target}");
        }
    }
    Ok(())
}

fn find_job(store: &remy_store::Store, id: &str) -> Result<String> {
    store
        .list_jobs()?
        .into_iter()
        .map(|j| j.0)
        .find(|jid| jid == id || jid.starts_with(id))
        .ok_or_else(|| anyhow::anyhow!("unknown job {id}"))
}

fn approvals_cmd(op: ApprovalOp) -> Result<()> {
    // The live queue exists only inside a running engine; one-shot CLI
    // shows the persisted audit trail. Approve/deny happen in `remy chat`
    // at request time — approvals never persist as reusable tokens.
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
    match op {
        ApprovalOp::List => {
            let rows = store.get_audit(20)?;
            if rows.is_empty() {
                println!("no audit events");
            }
            for (k, d) in rows {
                println!("{k}: {d}");
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use remy_gui::GuiEngine as _;

    fn test_backend(cfg_path: std::path::PathBuf) -> Backend {
        let cfg = remy_core::RemyConfig::default();
        Backend {
            engine: remy_core::Engine::new(cfg.clone()),
            store: remy_store::Store::open_memory().unwrap(),
            conv: std::sync::Mutex::new(String::new()),
            known: std::sync::Mutex::new(std::collections::HashMap::new()),
            queue: remy_security::ApprovalQueue::new(std::time::Duration::from_secs(60)),
            slot: std::sync::Arc::new(runtime::ApprovalSlot::default()),
            jobs: remy_tools::terminal::Jobs::shared(),
            cfg,
            cfg_path,
            live: std::sync::Mutex::new(LiveOverrides::default()),
        }
    }

    fn tmp_cfg() -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "remy-gui-cfg-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        dir.join("config.toml")
    }

    /// GUI runs on the REAL backend: new chat, offline send, history,
    /// and conversation listing all work without a provider key.
    #[tokio::test]
    async fn gui_engine_new_send_history() {
        let b = test_backend(tmp_cfg());
        let id = b.new_conv().await.unwrap();
        let reply = b
            .send(Some(id.clone()), Some("hello".into()))
            .await
            .unwrap();
        assert!(reply.contains("(offline echo) hello"), "got: {reply}");
        let hist = b.history(&id).await.unwrap();
        assert!(hist.iter().any(|m| m.role == "user" && m.text == "hello"));
        assert!(hist.iter().any(|m| m.role == "assistant"));
        let convs = b.convs().await.unwrap();
        assert!(convs.iter().any(|c| c.id == id));
        // Rename + delete flow through to the store.
        b.rename_conv(&id, "renamed").await.unwrap();
        assert!(b
            .convs()
            .await
            .unwrap()
            .iter()
            .any(|c| c.title == "renamed"));
        b.delete_conv(&id).await.unwrap();
        assert!(b.convs().await.unwrap().iter().all(|c| c.id != id));
    }

    /// Approval popup decisions hit the REAL central queue, and resume
    /// continues the turn headlessly (no stdin).
    #[tokio::test]
    async fn gui_engine_approval_roundtrip() {
        let b = test_backend(tmp_cfg());
        let args = serde_json::json!({"command": "deploy prod"});
        let id = b.queue.request("run_command", &args);
        let pending = b.approvals().await.unwrap();
        assert!(pending
            .iter()
            .any(|a| a.id == id && a.tool == "run_command"));
        b.deny(&id).await.unwrap();
        assert!(b.approvals().await.unwrap().is_empty());
        let id2 = b.queue.request("run_command", &args);
        b.approve(&id2).await.unwrap();
        assert!(b.queue.check_executable(&id2, "run_command", &args));
    }

    /// Channel switch persists without touching the install; offline it
    /// reports "switching blind" and still records the choice.
    #[tokio::test]
    async fn gui_engine_channel_switch_persists() {
        std::env::set_var("REMY_UPDATE_API_BASE", "http://127.0.0.1:9");
        let path = tmp_cfg();
        let b = test_backend(path.clone());
        assert_eq!(b.update_channel().await.unwrap(), "stable");
        let report = b.set_update_channel("nightly", false).await.unwrap();
        assert!(report.contains("nightly"), "got: {report}");
        assert!(
            report.contains("installed version unchanged"),
            "got: {report}"
        );
        let saved = remy_core::RemyConfig::load(&path).unwrap();
        assert_eq!(saved.update.channel, "nightly");
        assert_eq!(b.update_channel().await.unwrap(), "nightly");
        // Status view reflects channel + never-checked state.
        let st = b.status().await.unwrap();
        assert_eq!(st.update_channel, "nightly");
        assert_eq!(st.update_latest, "never checked");
        assert!(!st.update_available);
        std::env::remove_var("REMY_UPDATE_API_BASE");
    }

    /// Settings writes persist to the config file AND flip the live loop.
    #[tokio::test]
    async fn gui_engine_settings_persist_and_apply() {
        let path = tmp_cfg();
        let b = test_backend(path.clone());
        assert!(b.compression_on());
        b.set_compression(false).await.unwrap();
        assert!(!b.compression_on());
        let saved = remy_core::RemyConfig::load(&path).unwrap();
        assert!(!saved.compression_ctl.enabled);
        b.set_model("anthropic", "claude-x").await.unwrap();
        let ep = b.main_endpoint();
        assert_eq!(ep.model, "claude-x");
        assert_eq!(ep.api_key_env, "ANTHROPIC_API_KEY");
        let saved = remy_core::RemyConfig::load(&path).unwrap();
        assert_eq!(saved.main.model, "claude-x");
    }
}
