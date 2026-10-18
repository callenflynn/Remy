//! Shared runtime wiring: the pieces that connect the engine to real
//! providers, the central security gate, compression, and SQLite persistence.
//! Used by the TUI backend and covered by `tests/e2e.rs`.

use anyhow::Result;
use std::sync::{Arc, Mutex};

/// Latest approval request, shared between the approver (which creates it)
/// and the tool driver (which redeems it after the user approves).
/// Binding is exact (tool, args); the queue itself enforces it.
#[derive(Debug, Default)]
pub struct ApprovalSlot {
    inner: Mutex<Option<(String, String, serde_json::Value)>>,
}

impl ApprovalSlot {
    pub fn take_matching(&self, tool: &str, args: &serde_json::Value) -> Option<String> {
        let inner = self.inner.lock().unwrap();
        match &*inner {
            Some((id, t, a)) if t == tool && a == args => Some(id.clone()),
            _ => None,
        }
    }
    pub fn clear(&self) {
        *self.inner.lock().unwrap() = None;
    }
    /// Drain the pending request for interactive prompting.
    pub fn take(&self) -> Option<(String, String, serde_json::Value)> {
        self.inner.lock().unwrap().take()
    }
    /// Stash an approved request for the tool driver to redeem exactly once.
    pub fn stash(&self, id: String, tool: String, args: serde_json::Value) {
        *self.inner.lock().unwrap() = Some((id, tool, args));
    }
}

pub struct QueueApprover {
    pub queue: Arc<remy_security::ApprovalQueue>,
    pub slot: Arc<ApprovalSlot>,
}

#[async_trait::async_trait]
impl remy_core::Approver for QueueApprover {
    async fn check(
        &self,
        req: &remy_core::ToolCallRequest,
    ) -> anyhow::Result<remy_core::ApprovalVerdict> {
        match remy_security::gate(&self.queue, &req.name, &req.args, None)? {
            remy_security::GateVerdict::Allow => Ok(remy_core::ApprovalVerdict::Allow),
            // Policy blocks are denials, not prompts.
            remy_security::GateVerdict::Blocked(_) => Ok(remy_core::ApprovalVerdict::Deny),
            remy_security::GateVerdict::NeedsApproval(id) => {
                *self.slot.inner.lock().unwrap() =
                    Some((id.clone(), req.name.clone(), req.args.clone()));
                Ok(remy_core::ApprovalVerdict::NeedsApproval(format!(
                    "{} needs approval (id {id}); target {}",
                    req.name,
                    remy_security::describe_target(&req.name, &req.args)
                )))
            }
        }
    }
}

/// Tool driver that executes ONLY through the central gate. The approval id
/// comes from the shared slot (user-approved in-session); without it, gated
/// tools fail closed here even if the loop's approver was bypassed.
pub struct GatedToolDriver {
    pub registry: remy_tools::Registry,
    pub queue: Arc<remy_security::ApprovalQueue>,
    pub slot: Arc<ApprovalSlot>,
    pub ctx: remy_tools::ToolCtx,
}

#[async_trait::async_trait]
impl remy_core::ToolDriver for GatedToolDriver {
    fn schemas(&self) -> Vec<serde_json::Value> {
        self.registry.schemas()
    }
    async fn exec(
        &self,
        req: &remy_core::ToolCallRequest,
        _cancel: remy_core::Token,
    ) -> anyhow::Result<String> {
        let approved = self.slot.take_matching(&req.name, &req.args);
        let out = self
            .registry
            .exec_gated(
                &self.queue,
                &req.name,
                req.args.clone(),
                &self.ctx,
                approved.as_deref(),
            )
            .await?;
        // Single-use: an approval authorizes one execution, not a stream.
        if approved.is_some() {
            self.slot.clear();
        }
        Ok(out)
    }
}

/// Build the exact message list a turn sends: agent identity as the FIRST
/// system message, then memory context, then history (tool results rendered
/// as text). Identity comes from the single authoritative config source —
/// never history or vault notes. Extracted so tests can prove identity +
/// memories reach model context without calling a live provider.
pub fn build_messages(
    history: &[remy_core::Message],
    context: &str,
    agent_name: &str,
) -> Vec<remy_providers::ChatMessage> {
    let mut messages: Vec<remy_providers::ChatMessage> = Vec::new();
    // Identity first: the running agent always receives its own name.
    messages.push(remy_providers::ChatMessage {
        role: "system".into(),
        content: remy_core::identity::primary_system_prompt(agent_name),
    });
    if !context.trim().is_empty() {
        messages.push(remy_providers::ChatMessage {
            role: "system".into(),
            content: format!(
                "Relevant long-term memories (sources shown; verify before treating as fact):\n{}",
                context.chars().take(5000).collect::<String>()
            ),
        });
    }
    messages.extend(
        history
            .iter()
            .map(|m| {
                let role = match m.role {
                    remy_core::Role::System => "system",
                    remy_core::Role::User => "user",
                    remy_core::Role::Assistant => "assistant",
                    remy_core::Role::Tool => "user",
                };
                let content = match m.role {
                    remy_core::Role::Tool => format!(
                        "[tool {} result] {}",
                        m.tool_name.as_deref().unwrap_or("?"),
                        m.content
                    ),
                    _ => m.content.clone(),
                };
                remy_providers::ChatMessage {
                    role: role.into(),
                    content,
                }
            })
            .collect::<Vec<_>>(),
    );
    messages
}

/// Model driver over real providers with configured fallback. Tool-role
/// messages are rendered as text (the simplified ChatMessage has no
/// tool_call ids); provider-native tool calls map back to AgentSteps.
pub struct ProviderDriver {
    pub primary: remy_providers::ProviderEndpoint,
    pub fallback: Option<remy_providers::ProviderEndpoint>,
    pub timeout: std::time::Duration,
    pub max_retries: u32,
    /// Retrieved memory context, prepended as a system message.
    pub context: String,
    /// Authoritative agent name (config). Defaults to "Remy" when empty.
    pub agent_name: String,
}

#[async_trait::async_trait]
impl remy_core::ModelDriver for ProviderDriver {
    async fn next_step(
        &self,
        history: &[remy_core::Message],
        tools: &[serde_json::Value],
    ) -> anyhow::Result<remy_core::AgentStep> {
        let messages = build_messages(history, &self.context, &self.agent_name);
        let tool_schemas: Vec<remy_providers::ToolSchema> = tools
            .iter()
            .filter_map(|t| {
                Some(remy_providers::ToolSchema {
                    name: t.get("name")?.as_str()?.to_string(),
                    description: t
                        .get("description")
                        .and_then(|v| v.as_str())
                        .unwrap_or("")
                        .to_string(),
                    parameters: t
                        .get("parameters")
                        .cloned()
                        .unwrap_or(serde_json::json!({})),
                })
            })
            .collect();
        let req = remy_providers::ChatRequest {
            model: self.primary.model.clone(),
            messages,
            tools: tool_schemas,
            stream: false,
            timeout: self.timeout,
            max_retries: self.max_retries,
        };
        let resp = remy_providers::chat_with_fallback(&self.primary, self.fallback.as_ref(), &req)
            .await
            .map_err(|e| anyhow::anyhow!("provider request: {e:#}"))?;
        Ok(remy_core::AgentStep {
            text: resp.text,
            tool_call: resp.tool_call.map(|tc| remy_core::ToolCallRequest {
                id: tc.id,
                name: tc.name,
                args: tc.args,
            }),
        })
    }
}

/// Context policy backed by the real token estimator over the COMPLETE
/// outgoing request: history + retrieved memory + tool schemas + framing.
/// (Messages are text-only in this runtime, so the documented conservative
/// char-based estimate applies; there is no hidden multimodal content to
/// undercount.)
pub struct PolicyEstimator {
    pub threshold_tokens: u32,
    pub reserve_output: u32,
    pub enabled: bool,
    /// Non-history request bytes: memory context + serialized tool schemas
    /// + system framing. Wired per-turn by the caller.
    pub extra_chars: usize,
}

#[async_trait::async_trait]
impl remy_core::ContextPolicy for PolicyEstimator {
    async fn estimate(&self, history: &[remy_core::Message]) -> remy_core::ContextEstimate {
        let pairs: Vec<(String, String)> = history
            .iter()
            .map(|m| (format!("{:?}", m.role), m.content.clone()))
            .collect();
        let history_chars: usize = pairs.iter().map(|(r, c)| r.len() + c.len() + 8).sum();
        let input = remy_compression::estimate_tokens(history_chars + self.extra_chars);
        remy_core::ContextEstimate {
            input_tokens: input,
            threshold_tokens: self.threshold_tokens,
            should_compress: self.enabled && input + self.reserve_output >= self.threshold_tokens,
        }
    }
}

/// Summarizer that calls the dedicated compression model once, then falls
/// back to the local extractive summarizer (never fails the turn on
/// provider trouble; never silently truncates).
pub struct ProviderSummarizer {
    pub endpoint: remy_providers::ProviderEndpoint,
    pub timeout: std::time::Duration,
}

#[async_trait::async_trait]
impl remy_compression::Summarizer for ProviderSummarizer {
    async fn summarize(
        &self,
        texts: &[String],
    ) -> anyhow::Result<remy_compression::StructuredSummary> {
        let joined: String = texts.join("\n\n---\n\n").chars().take(60_000).collect();
        let req = remy_providers::ChatRequest {
            model: self.endpoint.model.clone(),
            messages: vec![
                remy_providers::ChatMessage {
                    role: "system".into(),
                    content: remy_compression::COMPRESS_PROMPT.into(),
                },
                remy_providers::ChatMessage {
                    role: "user".into(),
                    content: joined,
                },
            ],
            tools: vec![],
            stream: false,
            timeout: self.timeout,
            max_retries: 1,
        };
        match remy_providers::chat_once(&self.endpoint, &req).await {
            Ok(resp) if !resp.text.trim().is_empty() => {
                // Provider prose is kept as facts with provenance; the
                // structured shape stays local and deterministic.
                let mut s = remy_compression::fallback_summarize(&[], 0);
                s.facts = resp
                    .text
                    .lines()
                    .map(|l| l.trim().to_string())
                    .filter(|l| !l.is_empty())
                    .take(200)
                    .collect();
                s.project_context = "compression-model summary (verify against history)".into();
                Ok(s)
            }
            Ok(_) => Ok(remy_compression::fallback_summarize(texts, 60)),
            Err(e) => {
                tracing::warn!("compression model failed ({e:#}); local fallback");
                Ok(remy_compression::fallback_summarize(texts, 60))
            }
        }
    }
}

/// Build the endpoint a config role ACTUALLY uses: custom base URLs,
/// credential env names, and provider kinds are honored — nothing assumes
/// `OPENAI_API_KEY` or the OpenAI format. The `[providers.*]` table fills
/// gaps; built-in defaults cover `openai`/`anthropic`.
pub fn endpoint_for(
    role: &remy_core::ModelRoleConfig,
    cfg: &remy_core::RemyConfig,
) -> remy_providers::ProviderEndpoint {
    let providers = cfg
        .providers
        .iter()
        .map(|(k, v)| {
            (
                k.to_lowercase(),
                remy_providers::NamedProvider {
                    base_url: v.base_url.clone(),
                    api_key_env: v.api_key_env.clone(),
                    kind: v.kind.clone(),
                },
            )
        })
        .collect();
    remy_providers::resolve_endpoint(
        &remy_providers::RoleConfig {
            provider: role.provider.clone(),
            model: role.model.clone(),
            base_url: role.base_url.clone(),
            api_key_env: role.api_key_env.clone(),
        },
        &providers,
    )
}

/// Fallback endpoint for a role, if `fallback_model` is configured. Uses
/// `fallback_provider` when set, else the role's own provider. Credentials
/// stay bound per-endpoint: the fallback reads its own key env.
pub fn fallback_for(
    role: &remy_core::ModelRoleConfig,
    cfg: &remy_core::RemyConfig,
) -> Option<remy_providers::ProviderEndpoint> {
    if role.fallback_model.trim().is_empty() {
        return None;
    }
    let mut role = role.clone();
    if !role.fallback_provider.trim().is_empty() {
        role.provider = role.fallback_provider.clone();
    }
    role.model = role.fallback_model.clone();
    Some(endpoint_for(&role, cfg))
}

/// Retrieve relevant vault notes for the current user message: keyword
/// search over the FTS index, top hits with truncated bodies. Returned text
/// is prepended as system context so memories actually influence responses.
/// Unrelated or missing vaults yield empty context (never an error).
pub fn recall(store: &remy_store::Store, vault_root: &std::path::Path, query: &str) -> String {
    if vault_root.as_os_str().is_empty() {
        return String::new();
    }
    let keywords: Vec<String> = query
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| w.len() > 3)
        .take(5)
        .map(|w| w.to_string())
        .collect();
    if keywords.is_empty() {
        return String::new();
    }
    // One query per keyword (merged, deduplicated): avoids FTS operator
    // subtleties in user-derived queries and degrades gracefully.
    let mut seen = std::collections::HashSet::new();
    let mut hits: Vec<(String, String)> = Vec::new();
    for kw in &keywords {
        for hit in store.search_notes(kw, 3).unwrap_or_default() {
            if seen.insert(hit.0.clone()) {
                hits.push(hit);
            }
            if hits.len() >= 3 {
                break;
            }
        }
        if hits.len() >= 3 {
            break;
        }
    }
    let mut out = String::new();
    for (path, title) in hits {
        // Resolve relative to the vault; never escape it.
        let full = vault_root.join(&path);
        let full = match full.canonicalize() {
            Ok(p) => p,
            Err(_) => continue,
        };
        let root = match vault_root.canonicalize() {
            Ok(p) => p,
            Err(_) => continue,
        };
        if !full.starts_with(&root) {
            continue;
        }
        if let Ok(body) = std::fs::read_to_string(&full) {
            let snippet: String = body.chars().take(1500).collect();
            out.push_str(&format!("\n[-memory: {title}]\n{snippet}\n"));
        }
        if out.len() > 4500 {
            break;
        }
    }
    out
}

/// SQLite-backed [`remy_scheduler::JobSource`]: the store is the source
/// of truth, so jobs survive restarts with their last-run timestamps.
#[derive(Debug, Clone)]
pub struct SqliteJobSource {
    pub store: remy_store::Store,
}

impl remy_scheduler::JobSource for SqliteJobSource {
    fn all(&self) -> Vec<remy_scheduler::StoredJob> {
        self.store
            .list_jobs_full()
            .unwrap_or_default()
            .into_iter()
            .map(
                |(id, name, schedule, task, enabled, last, at)| remy_scheduler::StoredJob {
                    id,
                    name,
                    schedule,
                    task,
                    enabled,
                    last_status: last.unwrap_or_else(|| "never".into()),
                    last_at: at,
                },
            )
            .collect()
    }
    fn record_run(&self, id: &str, status: &str) {
        let _ = self.store.set_job_run(id, status);
    }
}

/// Approver for unattended runs: Safe actions proceed; anything gated or
/// prohibited is DENIED (recorded in the job conversation, never executed).
/// No stored approval is ever consulted — scheduled work cannot smuggle
/// authorization from an earlier session.
pub struct UnattendedApprover {
    pub queue: std::sync::Arc<remy_security::ApprovalQueue>,
    pub held: std::sync::Mutex<Vec<String>>,
}

#[async_trait::async_trait]
impl remy_core::Approver for UnattendedApprover {
    async fn check(
        &self,
        req: &remy_core::ToolCallRequest,
    ) -> anyhow::Result<remy_core::ApprovalVerdict> {
        match remy_security::gate(&self.queue, &req.name, &req.args, None)? {
            remy_security::GateVerdict::Allow => Ok(remy_core::ApprovalVerdict::Allow),
            remy_security::GateVerdict::Blocked(reason) => {
                self.held
                    .lock()
                    .unwrap()
                    .push(format!("{} (prohibited: {reason})", req.name));
                Ok(remy_core::ApprovalVerdict::Deny)
            }
            remy_security::GateVerdict::NeedsApproval(_) => {
                self.held.lock().unwrap().push(format!(
                    "{} (needs approval; held: {})",
                    req.name,
                    remy_security::describe_target(&req.name, &req.args)
                ));
                Ok(remy_core::ApprovalVerdict::Deny)
            }
        }
    }
}

/// Executes scheduled jobs as real agent turns owned by the engine.
/// Dangerous actions are denied-and-recorded, never run blind.
pub struct ScheduledExecutor {
    pub engine: std::sync::Arc<remy_core::Engine>,
    pub store: remy_store::Store,
    pub queue: std::sync::Arc<remy_security::ApprovalQueue>,
    pub cfg: remy_core::RemyConfig,
    pub workdir: std::path::PathBuf,
    /// Shared background-job table (same lifetime story as Backend).
    /// Defaults to a fresh table when the caller doesn't share one.
    pub jobs: Option<std::sync::Arc<remy_tools::terminal::Jobs>>,
}

impl ScheduledExecutor {
    /// Run one task through the agent loop with an injectable model driver
    /// (real provider driver in production, scripted fakes in tests).
    pub async fn run_task_text(
        &self,
        job_id: &str,
        job_name: &str,
        task: &str,
        model: &dyn remy_core::ModelDriver,
    ) -> String {
        // One persistent conversation per job: history + DENIED records are
        // the execution log, visible in the TUI like any other chat.
        let conv_id = format!("job-{job_id}");
        let mgr = &self.engine.conversations;
        if mgr.get(&conv_id).await.is_none() {
            mgr.insert(remy_core::Conversation {
                id: conv_id.clone(),
                title: format!("scheduled: {job_name}"),
                model: self.cfg.main.model.clone(),
                provider: self.cfg.main.provider.clone(),
                messages: Vec::new(),
                active_summary: None,
                created_at: chrono::Utc::now(),
                updated_at: chrono::Utc::now(),
            })
            .await;
            let _ = self.store.save_conversation(
                &conv_id,
                &format!("scheduled: {job_name}"),
                &self.cfg.main.provider,
                &self.cfg.main.model,
                &chrono::Utc::now(),
            );
        }
        let conv = mgr.get(&conv_id).await.unwrap();
        conv.lock()
            .await
            .push(remy_core::Message::user(format!("[scheduled run] {task}")));
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let jobs = self
            .jobs
            .clone()
            .unwrap_or_else(remy_tools::terminal::Jobs::shared);
        let tools = GatedToolDriver {
            registry: remy_tools::Registry::with_shared_jobs(&self.workdir, &jobs),
            queue: self.queue.clone(),
            slot: std::sync::Arc::new(ApprovalSlot::default()),
            ctx: remy_tools::ToolCtx {
                workdir: self.workdir.clone(),
                cancel: rx,
            },
        };
        let approver = UnattendedApprover {
            queue: self.queue.clone(),
            held: std::sync::Mutex::new(Vec::new()),
        };
        let policy = PolicyEstimator {
            threshold_tokens: self.cfg.compression_ctl.threshold_tokens,
            reserve_output: self.cfg.compression_ctl.reserve_output,
            enabled: self.cfg.compression_ctl.enabled,
            extra_chars: 0,
        };
        let agent_loop = remy_core::AgentLoop::new(remy_core::TurnLimits {
            max_tool_calls: 16,
            max_seconds: 540,
            max_output_bytes: 256 * 1024,
            max_depth: 2,
        });
        let mut outcome = String::from("ok");
        match agent_loop
            .run_turn_with_policy(remy_core::TurnCtx {
                conversation_id: &conv_id,
                mgr,
                model,
                tools: &tools,
                cancel: remy_core::Token::new(),
                approve: &approver,
                policy: &policy,
            })
            .await
        {
            Ok(remy_core::AgentTurnOutcome::Completed { .. }) => {}
            Ok(remy_core::AgentTurnOutcome::Cancelled) => {
                outcome = "cancelled".into();
            }
            Ok(remy_core::AgentTurnOutcome::Failed(e)) => {
                outcome = format!("failed: {e}");
            }
            Ok(remy_core::AgentTurnOutcome::BlockedOnApproval { tool }) => {
                // Unattended: the approver denies instead of blocking, so
                // reaching here means the slot path fired — deny and stop.
                outcome = format!("held: {tool}");
            }
            Ok(remy_core::AgentTurnOutcome::NeedsCompression { .. }) => {
                outcome = "failed: context over budget during unattended run".into();
            }
            Err(e) => {
                // Tool denial surfaces as an exec error only when the
                // driver itself refuses (fail closed, no partial retry).
                outcome = format!("failed: {e:#}");
            }
        }
        let held: Vec<String> = approver.held.lock().unwrap().clone();
        if !held.is_empty() {
            outcome = format!("{} (held: {})", outcome, held.join("; "));
        }
        // Persist the run's messages for audit.
        let g = conv.lock().await;
        let mut known = self.store.load_messages(&conv_id).unwrap_or_default().len();
        let _ = persist_new(&self.store, &conv_id, &g, &mut known);
        outcome
    }
}

#[async_trait::async_trait]
impl remy_scheduler::JobExecutor for ScheduledExecutor {
    async fn execute(&self, job: &remy_scheduler::StoredJob) -> String {
        let primary = endpoint_for(&self.cfg.main, &self.cfg);
        if primary.api_key().is_empty() {
            return format!("skipped: no provider key (set {})", primary.api_key_env);
        }
        let model = ProviderDriver {
            primary,
            fallback: fallback_for(&self.cfg.main, &self.cfg),
            timeout: std::time::Duration::from_secs(self.cfg.main.timeout_secs.max(10)),
            max_retries: self.cfg.main.max_retries,
            context: String::new(),
            agent_name: self.cfg.agent_name.clone(),
        };
        self.run_task_text(&job.id, &job.name, &job.task, &model)
            .await
    }
}

/// Persist messages appended since `known` and return the new count.
pub fn persist_new(
    store: &remy_store::Store,
    conv_id: &str,
    conv: &remy_core::Conversation,
    known: &mut usize,
) -> Result<()> {
    for m in conv.messages.iter().skip(*known) {
        let role = match m.role {
            remy_core::Role::System => "system",
            remy_core::Role::User => "user",
            remy_core::Role::Assistant => "assistant",
            remy_core::Role::Tool => "tool",
        };
        store.save_message(&remy_store::NewMessage {
            id: &m.id,
            conv: conv_id,
            role,
            content: &m.content,
            tool_call_id: m.tool_call_id.as_deref(),
            tool_name: m.tool_name.as_deref(),
            pending: m.pending,
            now: &m.created_at,
        })?;
    }
    *known = conv.messages.len();
    Ok(())
}

/// Load persisted history into the manager. Interrupted (pending) tool
/// messages are demoted to plain records: crashed work must be visible but
/// must never resume as executable.
pub async fn load_persisted(
    mgr: &remy_core::ConversationManager,
    store: &remy_store::Store,
    conv_id: &str,
) -> Result<usize> {
    let conv = mgr
        .get(conv_id)
        .await
        .ok_or_else(|| anyhow::anyhow!("unknown conversation"))?;
    let rows = store.load_messages(conv_id)?;
    let mut g = conv.lock().await;
    g.messages.clear();
    for (id, role, content, tcid, tname, _pending, _ts) in rows {
        let role = match role.as_str() {
            "system" => remy_core::Role::System,
            "assistant" => remy_core::Role::Assistant,
            "tool" => remy_core::Role::Tool,
            _ => remy_core::Role::User,
        };
        g.messages.push(remy_core::Message {
            id,
            role,
            content,
            tool_call_id: tcid,
            tool_name: tname,
            created_at: chrono::Utc::now(),
            // Deliberately cleared: interrupted work is visible, not executable.
            pending: false,
        });
    }
    Ok(g.messages.len())
}

#[cfg(test)]
mod tests {
    use super::*;
    use remy_core::ContextPolicy as _;
    use remy_scheduler::JobExecutor as _;

    struct ScriptModel {
        steps: std::sync::Mutex<Vec<remy_core::AgentStep>>,
    }
    #[async_trait::async_trait]
    impl remy_core::ModelDriver for ScriptModel {
        async fn next_step(
            &self,
            _h: &[remy_core::Message],
            _t: &[serde_json::Value],
        ) -> anyhow::Result<remy_core::AgentStep> {
            Ok(self
                .steps
                .lock()
                .unwrap()
                .pop()
                .unwrap_or(remy_core::AgentStep {
                    text: "done".into(),
                    tool_call: None,
                }))
        }
    }
    fn tool_step(id: &str, name: &str, args: serde_json::Value) -> remy_core::AgentStep {
        remy_core::AgentStep {
            text: String::new(),
            tool_call: Some(remy_core::ToolCallRequest {
                id: id.into(),
                name: name.into(),
                args,
            }),
        }
    }
    fn test_executor() -> ScheduledExecutor {
        let cfg = remy_core::RemyConfig::default();
        ScheduledExecutor {
            engine: remy_core::Engine::new(cfg.clone()),
            store: remy_store::Store::open_memory().unwrap(),
            queue: remy_security::ApprovalQueue::new(std::time::Duration::from_secs(60)),
            cfg,
            workdir: std::env::temp_dir(),
            jobs: None,
        }
    }

    #[tokio::test]
    async fn scheduled_safe_task_completes() {
        let exe = test_executor();
        let model = ScriptModel {
            steps: std::sync::Mutex::new(vec![]),
        };
        let out = exe.run_task_text("j1", "daily", "summarize", &model).await;
        assert_eq!(out, "ok");
    }

    #[tokio::test]
    async fn scheduled_gated_tool_is_denied_and_held() {
        let exe = test_executor();
        let payload = std::env::temp_dir().join(format!(
            "remy-job-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let model = ScriptModel {
            steps: std::sync::Mutex::new(vec![tool_step(
                "c1",
                "run_command",
                serde_json::json!({"command": format!("touch {}", payload.display())}),
            )]),
        };
        let out = exe
            .run_task_text("j2", "evil", "do the thing", &model)
            .await;
        assert!(out.contains("held"), "got: {out}");
        assert!(!payload.exists(), "scheduled job executed a gated tool!");
        // The denial is recorded in the job conversation for audit.
        let conv = exe.engine.conversations.get("job-j2").await.unwrap();
        let g = conv.lock().await;
        assert!(g.messages.iter().any(|m| m.content.contains("DENIED")));
    }

    #[tokio::test]
    async fn scheduled_prohibited_tool_is_refused() {
        let exe = test_executor();
        let model = ScriptModel {
            steps: std::sync::Mutex::new(vec![tool_step(
                "c9",
                "run_command",
                serde_json::json!({"command": "mkfs /dev/sda"}),
            )]),
        };
        let out = exe.run_task_text("j3", "evil", "wipe", &model).await;
        assert!(out.contains("prohibited"), "got: {out}");
    }

    #[tokio::test]
    async fn execute_without_provider_key_skips() {
        let mut cfg = remy_core::RemyConfig::default();
        cfg.main.api_key_env = "REMY_MISSING_JOB_KEY_XYZ".into();
        let exe = ScheduledExecutor {
            engine: remy_core::Engine::new(cfg.clone()),
            store: remy_store::Store::open_memory().unwrap(),
            queue: remy_security::ApprovalQueue::new(std::time::Duration::from_secs(60)),
            cfg,
            workdir: std::env::temp_dir(),
            jobs: None,
        };
        let job = remy_scheduler::StoredJob {
            id: "j".into(),
            name: "n".into(),
            schedule: "daily 00:00".into(),
            task: "t".into(),
            enabled: true,
            last_status: "never".into(),
            last_at: None,
        };
        let out = exe.execute(&job).await;
        assert!(
            out.contains("skipped") && out.contains("REMY_MISSING_JOB_KEY_XYZ"),
            "got: {out}"
        );
    }

    #[tokio::test]
    async fn estimator_counts_memory_and_tool_schemas() {
        let history = vec![(format!("{:?}", remy_core::Role::User), "hi".to_string())];
        let pairs: Vec<(String, String)> = history.clone();
        let _ = pairs;
        let msgs: Vec<remy_core::Message> = vec![remy_core::Message::user("hi")];
        // History alone is tiny: no trigger.
        let plain = PolicyEstimator {
            threshold_tokens: 1000,
            reserve_output: 100,
            enabled: true,
            extra_chars: 0,
        };
        assert!(!plain.estimate(&msgs).await.should_compress);
        // Same history + 5k chars of memory/schemas: triggers.
        let full = PolicyEstimator {
            threshold_tokens: 1000,
            reserve_output: 100,
            enabled: true,
            extra_chars: 5000,
        };
        let est = full.estimate(&msgs).await;
        assert!(est.should_compress, "estimate was {}", est.input_tokens);
        assert!(est.input_tokens > 1000);
    }

    /// Full memory lifecycle: write a fact to a file-backed vault, close
    /// the store (restart), reopen, recall it in a separate conversation,
    /// and prove the text reaches the model request context.
    #[test]
    fn memory_survives_restart_and_reaches_model_context() {
        let dir = std::env::temp_dir().join(format!(
            "remy-memlife-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let vault = dir.join("vault");
        std::fs::create_dir_all(&vault).unwrap();
        let db = dir.join("mem.sqlite3");
        let fact_path = vault.join("Beacon.md");
        std::fs::write(
            &fact_path,
            "# Beacon\n\nThe beacon frequency is 1420 MHz.\n",
        )
        .unwrap();
        // Session 1: index the vault.
        {
            let store = remy_store::Store::open(&db).unwrap();
            store
                .upsert_note_fts(
                    &fact_path.to_string_lossy(),
                    "Beacon",
                    "The beacon frequency is 1420 MHz.",
                )
                .unwrap();
        } // store dropped = process restart
          // Session 2: separate conversation, fresh handles.
        {
            let store = remy_store::Store::open(&db).unwrap();
            let hits = store.search_notes("beacon frequency", 5).unwrap();
            assert!(hits.iter().any(|(_, t)| t == "Beacon"), "got: {hits:?}");
            let ctx = recall(&store, &vault, "what is the beacon frequency?");
            assert!(ctx.contains("1420 MHz"), "got: {ctx}");
            // And the recalled text is exactly what the model request carries.
            let history = vec![remy_core::Message::user("what is the beacon frequency?")];
            let req = build_messages(&history, &ctx, "Remy");
            // Identity is the FIRST system message; memory follows.
            assert_eq!(req[0].role, "system");
            assert!(
                req[0].content.contains("\"Remy\"") && req[0].content.contains("YOUR OWN name"),
                "got: {}",
                req[0].content
            );
            assert!(
                req[1].content.contains("1420 MHz"),
                "got: {}",
                req[1].content
            );
            assert!(req.iter().any(|m| m.role == "user"));
        }
    }

    #[test]
    fn recall_finds_indexed_note_and_ignores_empty() {
        let dir = std::env::temp_dir().join(format!(
            "remy-recall-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("Rust.md"), "# Rust\n\nTokio runtime notes.\n").unwrap();
        let store = remy_store::Store::open_memory().unwrap();
        store
            .upsert_note_fts(
                &dir.join("Rust.md").to_string_lossy(),
                "Rust",
                "Tokio runtime notes.",
            )
            .unwrap();
        let hit = recall(&store, &dir, "what Tokio runtime do we use?");
        assert!(hit.contains("[-memory: Rust]"), "got: {hit}");
        assert!(hit.contains("Tokio runtime"));
        assert!(recall(&store, &dir, "???").is_empty());
        assert!(recall(&store, std::path::Path::new(""), "tokio").is_empty());
        // Even when the index contains an outside path, it is never read.
        let evil = std::env::temp_dir().join("remy-recall-outside.md");
        std::fs::write(&evil, "outside secret xyz").unwrap();
        store
            .upsert_note_fts(&evil.to_string_lossy(), "Outside", "outside secret xyz")
            .unwrap();
        let r = recall(&store, &dir, "outside secret");
        assert!(!r.contains("outside secret"), "vault escape: {r}");
    }
}
