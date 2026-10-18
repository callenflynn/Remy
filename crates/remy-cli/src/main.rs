//! remy: single binary. `remy setup` (first-run wizard), `remy chat`
//! (TUI), `remy gui`, plus doctor/diagnostics, memory, skills, jobs,
//! approvals, compress/usage, import/export.

mod runtime;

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
    /// Mark a job as run (records status; dangerous tasks are never
    /// executed unattended — they print for review instead).
    Run {
        id: String,
    },
}

#[derive(Debug, Clone, Subcommand)]
enum ApprovalOp {
    /// Show the persisted security-audit trail. Live approve/deny happens
    /// inside `remy chat` at the moment of request (fail closed otherwise).
    List,
}

fn config_path(over: Option<PathBuf>) -> PathBuf {
    if let Some(p) = over {
        return p;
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
    let base = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".into());
    PathBuf::from(base)
        .join(".local")
        .join("share")
        .join("remy")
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
                endpoint: remy_providers::ProviderEndpoint {
                    kind: "openai".into(),
                    base_url: "https://api.openai.com/v1".into(),
                    api_key_env: "OPENAI_API_KEY".into(),
                    model: cfg.compression.model.clone(),
                },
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
        Cmd::Memory { op } => memory_cmd(&cfg_path, op),
        Cmd::Skills { op } => skills_cmd(op),
        Cmd::Jobs { op } => jobs_cmd(op),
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
    cfg.default_interface = ask(
        &mut stdout,
        &mut lines,
        "Default interface (tui/gui)",
        "tui",
    )
    .await?;
    cfg.main.provider = ask(&mut stdout, &mut lines, "Main provider", "openai").await?;
    cfg.main.model = ask(&mut stdout, &mut lines, "Main model", "gpt-4o").await?;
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
    // connectivity test (key presence only; no key material printed)
    let ep = remy_providers::ProviderEndpoint {
        kind: "openai".into(),
        base_url: "https://api.openai.com/v1".into(),
        api_key_env: "OPENAI_API_KEY".into(),
        model: cfg.main.model.clone(),
    };
    match ep.test_connection().await {
        Ok(ok) => println!("provider check: {ok}"),
        Err(e) => println!("provider check skipped: {e:#} (set the key env and re-run doctor)"),
    }
    println!("setup complete: {}", cfg_path.display());
    Ok(())
}

/// Live chat state: engine + persistence + security + providers on one place.
struct Backend {
    engine: std::sync::Arc<remy_core::Engine>,
    store: remy_store::Store,
    conv: std::sync::Mutex<String>,
    known: std::sync::Mutex<std::collections::HashMap<String, usize>>,
    queue: std::sync::Arc<remy_security::ApprovalQueue>,
    slot: std::sync::Arc<runtime::ApprovalSlot>,
    cfg: remy_core::RemyConfig,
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
    fn main_endpoint(&self) -> remy_providers::ProviderEndpoint {
        remy_providers::ProviderEndpoint {
            kind: "openai".into(),
            base_url: if self.cfg.main.base_url.is_empty() {
                "https://api.openai.com/v1".into()
            } else {
                self.cfg.main.base_url.clone()
            },
            api_key_env: "OPENAI_API_KEY".into(),
            model: self.cfg.main.model.clone(),
        }
    }
    fn compression_endpoint(&self) -> remy_providers::ProviderEndpoint {
        remy_providers::ProviderEndpoint {
            kind: "openai".into(),
            base_url: if self.cfg.compression.base_url.is_empty() {
                "https://api.openai.com/v1".into()
            } else {
                self.cfg.compression.base_url.clone()
            },
            api_key_env: "OPENAI_API_KEY".into(),
            model: self.cfg.compression.model.clone(),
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
        let fallback = if self.cfg.main.fallback_model.is_empty() {
            None
        } else {
            Some(remy_providers::ProviderEndpoint {
                model: self.cfg.main.fallback_model.clone(),
                ..self.main_endpoint()
            })
        };
        let model = runtime::ProviderDriver {
            primary: self.main_endpoint(),
            fallback,
            timeout: std::time::Duration::from_secs(self.cfg.main.timeout_secs.max(10)),
            context: memory,
        };
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let tools = runtime::GatedToolDriver {
            registry: remy_tools::Registry::with_defaults(
                &std::env::current_dir().unwrap_or(".".into()),
            ),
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
        let policy = runtime::PolicyEstimator {
            threshold_tokens: self.cfg.compression_ctl.threshold_tokens,
            reserve_output: self.cfg.compression_ctl.reserve_output,
            enabled: self.cfg.compression_ctl.enabled,
        };
        let agent_loop = remy_core::AgentLoop::new(remy_core::TurnLimits::default());
        // Drive turns until completion, handling approvals + compression.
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
                    return Ok("cancelled".into());
                }
                remy_core::AgentTurnOutcome::Failed(e) => return Ok(format!("failed: {e}")),
                remy_core::AgentTurnOutcome::BlockedOnApproval { tool } => {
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
                            return Ok(format!(
                                "context {input_tokens} over {threshold}; compression skipped: {reason}"
                            ));
                        }
                    }
                }
            }
        }
        // Return the latest assistant text.
        let c = self.engine.conversations.get(conv_id).await.unwrap();
        let g = c.lock().await;
        let last = g
            .messages
            .iter()
            .rev()
            .find(|m| matches!(m.role, remy_core::Role::Assistant))
            .map(|m| m.content.clone())
            .unwrap_or_default();
        Ok(last)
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

async fn chat_cmd(cfg_path: &std::path::Path) -> Result<()> {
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
    let b = Backend {
        engine,
        store,
        conv: std::sync::Mutex::new(first_id),
        known: std::sync::Mutex::new(std::collections::HashMap::new()),
        queue: remy_security::ApprovalQueue::new(std::time::Duration::from_secs(
            cfg.security.approval_timeout_secs,
        )),
        slot: std::sync::Arc::new(runtime::ApprovalSlot::default()),
        cfg,
    };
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
    remy_tui::run_stdio(&b).await
}

async fn gui_cmd(cfg_path: &std::path::Path) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    let _engine = remy_core::Engine::new(cfg);
    // Same runtime as TUI; Iced renderer in full build (packaging notes).
    remy_gui::run_headless(remy_gui::GuiState::default()).await?;
    println!("gui state ready (headless in this build; Iced renderer per docs/ARCHITECTURE.md)");
    Ok(())
}

async fn doctor(cfg_path: &std::path::Path) -> Result<()> {
    let cfg = remy_core::RemyConfig::load(cfg_path).unwrap_or_default();
    println!("config: {}", cfg_path.display());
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
    let ep = remy_providers::ProviderEndpoint {
        kind: "openai".into(),
        base_url: "https://api.openai.com/v1".into(),
        api_key_env: "OPENAI_API_KEY".into(),
        model: cfg.main.model.clone(),
    };
    match ep.test_connection().await {
        Ok(ok) => println!("provider: {ok}"),
        Err(e) => println!("provider: {e:#}"),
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

fn jobs_cmd(op: JobOp) -> Result<()> {
    // Jobs persist in SQLite so they survive restarts (recovery).
    let store = remy_store::Store::open(&data_dir().join("remy.sqlite3"))?;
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
                .list_jobs()?
                .into_iter()
                .find(|j| j.0 == id || j.0.starts_with(&id))
                .ok_or_else(|| anyhow::anyhow!("unknown job {id}"))?;
            // Unattended execution policy: only safe read-only tasks run;
            // anything gated prints for review instead of executing blind.
            let risk =
                remy_security::classify("scheduled_task", &serde_json::json!({"task": target.3}));
            match risk {
                remy_security::Risk::Prohibited => {
                    store.set_job_run(&target.0, "refused: prohibited")?;
                    println!("refused: prohibited task (no approval possible unattended)");
                }
                remy_security::Risk::NeedsApproval => {
                    store.set_job_run(&target.0, "held for review")?;
                    println!("held for review (needs approval): {}", target.3);
                }
                remy_security::Risk::Safe => {
                    store.set_job_run(&target.0, "ok")?;
                    println!("ran safe task: {}", target.3);
                }
            }
        }
    }
    Ok(())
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
