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

/// Model driver over real providers with configured fallback. Tool-role
/// messages are rendered as text (the simplified ChatMessage has no
/// tool_call ids); provider-native tool calls map back to AgentSteps.
pub struct ProviderDriver {
    pub primary: remy_providers::ProviderEndpoint,
    pub fallback: Option<remy_providers::ProviderEndpoint>,
    pub timeout: std::time::Duration,
    /// Retrieved memory context, prepended as a system message.
    pub context: String,
}

#[async_trait::async_trait]
impl remy_core::ModelDriver for ProviderDriver {
    async fn next_step(
        &self,
        history: &[remy_core::Message],
        tools: &[serde_json::Value],
    ) -> anyhow::Result<remy_core::AgentStep> {
        let mut messages: Vec<remy_providers::ChatMessage> = Vec::new();
        if !self.context.trim().is_empty() {
            messages.push(remy_providers::ChatMessage {
                role: "system".into(),
                content: format!(
                    "Relevant long-term memories (sources shown; verify before treating as fact):\n{}",
                    self.context.chars().take(5000).collect::<String>()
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

/// Context policy backed by the real token estimator.
pub struct PolicyEstimator {
    pub threshold_tokens: u32,
    pub reserve_output: u32,
    pub enabled: bool,
}

#[async_trait::async_trait]
impl remy_core::ContextPolicy for PolicyEstimator {
    async fn estimate(&self, history: &[remy_core::Message]) -> remy_core::ContextEstimate {
        let pairs: Vec<(String, String)> = history
            .iter()
            .map(|m| (format!("{:?}", m.role), m.content.clone()))
            .collect();
        let input = remy_compression::estimate_messages(&pairs);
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
