//! remy-compression: automatic token-based conversation compression.
//! Separate from memory consolidation. Preserves originals, pending tool
//! state, and exact identifiers. Fail-closed with fallback + no silent truncate.

use serde::{Deserialize, Serialize};

/// Estimate tokens for a prompt. ~4 chars/token with 12% safety margin,
/// counted over ALL prompt components (not just visible text).
pub fn estimate_tokens(chars: usize) -> u32 {
    ((chars as f64 / 4.0) * 1.12).ceil() as u32
}

pub fn estimate_messages(msgs: &[(String, String)]) -> u32 {
    estimate_tokens(msgs.iter().map(|(r, c)| r.len() + c.len() + 8).sum())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompressionConfig {
    pub enabled: bool,
    pub threshold_tokens: u32,
    pub warning_tokens: u32,
    pub target_tokens: u32,
    pub protected_recent: usize,
    pub reserve_output: u32,
}

impl Default for CompressionConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            threshold_tokens: 40_000,
            warning_tokens: 32_000,
            target_tokens: 12_000,
            protected_recent: 10,
            reserve_output: 4_000,
        }
    }
}

#[derive(Debug, Clone)]
pub struct PromptParts {
    pub system: String,
    pub global_context: String,
    pub history: Vec<(String, String)>,
    pub tool_schemas_chars: usize,
    pub tool_results_chars: usize,
    pub memory_chars: usize,
    pub skill_chars: usize,
}

impl PromptParts {
    pub fn total_estimate(&self) -> u32 {
        let mut chars = self.system.len()
            + self.global_context.len()
            + self.tool_schemas_chars
            + self.tool_results_chars
            + self.memory_chars
            + self.skill_chars
            + 512;
        for (r, c) in &self.history {
            chars += r.len() + c.len() + 8;
        }
        estimate_tokens(chars)
    }
    pub fn should_compress(&self, cfg: &CompressionConfig) -> bool {
        cfg.enabled && self.total_estimate() + cfg.reserve_output >= cfg.threshold_tokens
    }
    pub fn should_warn(&self, cfg: &CompressionConfig) -> bool {
        cfg.enabled && self.total_estimate() + cfg.reserve_output >= cfg.warning_tokens
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StructuredSummary {
    pub goals: Vec<String>,
    pub instructions: Vec<String>,
    pub project_context: String,
    pub decisions: Vec<String>,
    pub facts: Vec<String>,
    pub constraints: Vec<String>,
    pub identifiers: Vec<String>,
    pub commands: Vec<(String, String)>,
    pub errors: Vec<String>,
    pub approaches_tried: Vec<String>,
    pub outstanding_tasks: Vec<String>,
    pub open_questions: Vec<String>,
    pub tool_outcomes: Vec<String>,
    pub note_refs: Vec<String>,
}

impl StructuredSummary {
    pub fn render(&self) -> String {
        let mut s = String::from("# Conversation summary (auto-compressed)\n");
        let sec = |s: &mut String, h: &str, items: &[String]| {
            if !items.is_empty() {
                s.push_str(&format!("\n## {h}\n"));
                for i in items {
                    s.push_str(&format!("- {i}\n"));
                }
            }
        };
        sec(&mut s, "Goals", &self.goals);
        sec(&mut s, "Stable instructions", &self.instructions);
        if !self.project_context.is_empty() {
            s.push_str(&format!("\n## Project context\n{}\n", self.project_context));
        }
        sec(&mut s, "Decisions", &self.decisions);
        sec(&mut s, "Facts", &self.facts);
        sec(&mut s, "Constraints", &self.constraints);
        sec(&mut s, "Exact identifiers (verbatim)", &self.identifiers);
        if !self.commands.is_empty() {
            s.push_str("\n## Commands and results\n");
            for (c, r) in &self.commands {
                s.push_str(&format!("- `{c}` => {r}\n"));
            }
        }
        sec(&mut s, "Errors", &self.errors);
        sec(&mut s, "Approaches tried", &self.approaches_tried);
        sec(&mut s, "Outstanding tasks", &self.outstanding_tasks);
        sec(&mut s, "Open questions", &self.open_questions);
        sec(&mut s, "Tool outcomes", &self.tool_outcomes);
        sec(&mut s, "Note references", &self.note_refs);
        s.push_str("\n> Provenance: auto-summary; verify against original history before treating claims as fact.\n");
        s
    }
}

/// Split messages into (compressible older, protected recent). Pending tool
/// messages are ALWAYS protected regardless of age.
pub fn split_protected(msgs: &[ProtectedMsg], keep_recent: usize) -> (Vec<usize>, Vec<usize>) {
    let n = msgs.len();
    let mut prot = Vec::new();
    let mut comp = Vec::new();
    for (i, m) in msgs.iter().enumerate() {
        if m.pending || i + keep_recent >= n {
            prot.push(i);
        } else {
            comp.push(i);
        }
    }
    (comp, prot)
}

#[derive(Debug, Clone)]
pub struct ProtectedMsg {
    pub pending: bool,
}

/// Deterministic local fallback summarizer (used when the compression model
/// is unreachable): extractive, verbatim-preserving, never invents facts.
pub fn fallback_summarize(texts: &[String], max_items: usize) -> StructuredSummary {
    let mut facts = Vec::new();
    for t in texts {
        for line in t.lines() {
            let l = line.trim();
            if l.is_empty() {
                continue;
            }
            if l.starts_with('#') || l.starts_with('-') || l.contains("`") || l.len() > 40 {
                facts.push(l.chars().take(300).collect());
                if facts.len() >= max_items {
                    break;
                }
            }
        }
        if facts.len() >= max_items {
            break;
        }
    }
    StructuredSummary {
        goals: vec![],
        instructions: vec![],
        project_context: String::new(),
        decisions: vec![],
        facts,
        constraints: vec![],
        identifiers: vec![],
        commands: vec![],
        errors: vec![],
        approaches_tried: vec![],
        outstanding_tasks: vec![],
        open_questions: vec![],
        tool_outcomes: vec![],
        note_refs: vec![],
    }
}

pub const COMPRESS_PROMPT: &str = "Summarize the older conversation for continuation. Preserve: goals, stable instructions, project context, decisions, facts, constraints, EXACT identifiers/paths/commands (verbatim), command results, errors, tried approaches, outstanding tasks, open questions, tool outcomes, note refs. Keep provenance; do not verify unverified claims; do not rewrite system instructions or permissions. Output Markdown with those sections.";

/// Produces a structured summary from older messages. The provider-backed
/// implementation calls the dedicated compression model; `FallbackSummarizer`
/// is extractive and runs offline. A summarizer must never rewrite system
/// instructions or grant permissions — enforced by prompt + output shape.
#[async_trait::async_trait]
pub trait Summarizer: Send + Sync {
    async fn summarize(&self, texts: &[String]) -> anyhow::Result<StructuredSummary>;
}

pub struct FallbackSummarizer {
    pub max_items: usize,
}

#[async_trait::async_trait]
impl Summarizer for FallbackSummarizer {
    async fn summarize(&self, texts: &[String]) -> anyhow::Result<StructuredSummary> {
        Ok(fallback_summarize(texts, self.max_items))
    }
}

#[derive(Debug, Clone)]
pub enum AutoCompressOutcome {
    Compressed {
        before_tokens: u32,
        after_tokens: u32,
        summary_chars: usize,
    },
    Skipped {
        reason: &'static str,
    },
}

/// Run one automatic compression pass over a conversation:
/// snapshot → protect recent + ALL pending tool messages → summarize older →
/// persist versioned checkpoint → resume with summary + protected messages.
///
/// Original messages are NEVER deleted here; the summary becomes
/// `active_summary` and the checkpoint is recorded in the store. Unrelated
/// conversations are untouched (per-conversation lock only).
///
/// Failure of `summarize` propagates WITHOUT modifying the conversation:
/// no truncation, no message loss (fail closed, caller retries or falls back).
pub async fn auto_compress(
    mgr: &remy_core::ConversationManager,
    store: &remy_store::Store,
    conv_id: &str,
    cfg: &CompressionConfig,
    summarizer: &dyn Summarizer,
) -> anyhow::Result<AutoCompressOutcome> {
    let conv = mgr
        .get(conv_id)
        .await
        .ok_or_else(|| anyhow::anyhow!("unknown conversation"))?;
    // Consistent snapshot under the conversation lock.
    let (flags, texts, before): (Vec<ProtectedMsg>, Vec<String>, u32) = {
        let c = conv.lock().await;
        let flags: Vec<ProtectedMsg> = c
            .messages
            .iter()
            .map(|m| ProtectedMsg { pending: m.pending })
            .collect();
        let pairs: Vec<(String, String)> = c
            .messages
            .iter()
            .map(|m| (format!("{:?}", m.role), m.content.clone()))
            .collect();
        let parts = PromptParts {
            system: String::new(),
            global_context: String::new(),
            history: pairs,
            tool_schemas_chars: 0,
            tool_results_chars: 0,
            memory_chars: 0,
            skill_chars: 0,
        };
        let before = parts.total_estimate();
        let texts: Vec<String> = c.messages.iter().map(|m| m.content.clone()).collect();
        (flags, texts, before)
    };
    if !cfg.enabled {
        return Ok(AutoCompressOutcome::Skipped { reason: "disabled" });
    }
    let (compressible, _protected) = split_protected(&flags, cfg.protected_recent);
    if compressible.is_empty() {
        return Ok(AutoCompressOutcome::Skipped {
            reason: "nothing compressible (all recent or pending)",
        });
    }
    let older: Vec<String> = compressible.iter().map(|&i| texts[i].clone()).collect();
    // Summarize BEFORE touching state: failure leaves everything intact.
    let summary = summarizer.summarize(&older).await?;
    let rendered = summary.render();
    let after = estimate_tokens(rendered.len() + (cfg.protected_recent * 400));
    // Guard against a useless pass that stays above the trigger (no loop).
    if after + cfg.reserve_output >= cfg.threshold_tokens && after >= before {
        return Ok(AutoCompressOutcome::Skipped {
            reason: "summary not smaller; refusing compression loop",
        });
    }
    {
        let mut c = conv.lock().await;
        c.active_summary = Some(rendered.clone());
    }
    store.record_compression(
        &uuid::Uuid::new_v4().to_string(),
        conv_id,
        before as i64,
        after as i64,
        &rendered,
    )?;
    tracing::info!(conv = conv_id, before, after, "conversation compressed");
    Ok(AutoCompressOutcome::Compressed {
        before_tokens: before,
        after_tokens: after,
        summary_chars: rendered.len(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn trigger_math() {
        let p = PromptParts {
            system: "x".repeat(1000),
            global_context: String::new(),
            history: vec![("user".into(), "y".repeat(150_000))],
            tool_schemas_chars: 0,
            tool_results_chars: 0,
            memory_chars: 0,
            skill_chars: 0,
        };
        let cfg = CompressionConfig::default();
        assert!(p.should_compress(&cfg));
    }
    #[test]
    fn pending_always_protected() {
        let msgs = vec![
            ProtectedMsg { pending: true },
            ProtectedMsg { pending: false },
            ProtectedMsg { pending: false },
        ];
        let (comp, prot) = split_protected(&msgs, 1);
        assert!(prot.contains(&0));
        assert!(!comp.contains(&0));
    }
    #[test]
    fn fallback_keeps_verbatim() {
        let s = fallback_summarize(&["run `cargo test --all` now".to_string()], 5);
        assert!(s.facts.iter().any(|f| f.contains("cargo test --all")));
    }

    struct Fail;
    #[async_trait::async_trait]
    impl Summarizer for Fail {
        async fn summarize(&self, _t: &[String]) -> anyhow::Result<StructuredSummary> {
            anyhow::bail!("compression model down")
        }
    }

    #[tokio::test]
    async fn compresses_old_keeps_pending_and_originals() {
        let mgr = remy_core::ConversationManager::new();
        let store = remy_store::Store::open_memory().unwrap();
        let id = mgr.create("t", "p", "m").await;
        {
            let c = mgr.get(&id).await.unwrap();
            let mut g = c.lock().await;
            for i in 0..30 {
                let mut m = remy_core::Message::user(format!(
                    "older message number {i} with `- [ ] task` and `cmd-{i}`"
                ));
                if i == 2 {
                    m.pending = true;
                    m.tool_call_id = Some("tc-keep".into());
                    m.tool_name = Some("run_command".into());
                }
                g.push(m);
            }
            g.push(remy_core::Message::user("recent hello"));
        }
        let cfg = CompressionConfig {
            protected_recent: 1,
            ..CompressionConfig::default()
        };
        let out = auto_compress(
            &mgr,
            &store,
            &id,
            &cfg,
            &FallbackSummarizer { max_items: 50 },
        )
        .await
        .unwrap();
        assert!(matches!(out, AutoCompressOutcome::Compressed { .. }));
        let c = mgr.get(&id).await.unwrap().lock().await.clone();
        // Originals retained: nothing deleted.
        assert_eq!(c.messages.len(), 31);
        // Pending tool message untouched and still pending.
        assert!(c.messages.iter().any(|m| m.pending));
        // Summary checkpoint set + recorded.
        assert!(c
            .active_summary
            .as_ref()
            .unwrap()
            .contains("auto-compressed"));
        let latest = store.latest_compression(&id).unwrap().unwrap();
        assert!(latest.2 < latest.1); // after < before
    }

    #[tokio::test]
    async fn summarizer_failure_changes_nothing() {
        let mgr = remy_core::ConversationManager::new();
        let store = remy_store::Store::open_memory().unwrap();
        let id = mgr.create("t", "p", "m").await;
        for i in 0..20 {
            mgr.get(&id)
                .await
                .unwrap()
                .lock()
                .await
                .push(remy_core::Message::user(format!("message {i}")));
        }
        let res = auto_compress(&mgr, &store, &id, &CompressionConfig::default(), &Fail).await;
        assert!(res.is_err());
        let c = mgr.get(&id).await.unwrap().lock().await.clone();
        assert_eq!(c.messages.len(), 20);
        assert!(c.active_summary.is_none());
    }

    /// Repeated compression is safe: originals intact, pending kept, and a
    /// second pass over the same history still resolves consistently.
    #[tokio::test]
    async fn repeated_compression_stays_consistent() {
        let mgr = remy_core::ConversationManager::new();
        let store = remy_store::Store::open_memory().unwrap();
        let id = mgr.create("t", "p", "m").await;
        for i in 0..30 {
            mgr.get(&id)
                .await
                .unwrap()
                .lock()
                .await
                .push(remy_core::Message::user(format!(
                    "older message {i} with `- [ ] job` and `cmd-{i}`"
                )));
        }
        let cfg = CompressionConfig {
            protected_recent: 1,
            ..CompressionConfig::default()
        };
        let sum = FallbackSummarizer { max_items: 50 };
        let first = auto_compress(&mgr, &store, &id, &cfg, &sum).await.unwrap();
        assert!(matches!(first, AutoCompressOutcome::Compressed { .. }));
        let n1 = mgr.get(&id).await.unwrap().lock().await.messages.len();
        // Second pass: nothing deleted, summary present, no corruption.
        let second = auto_compress(&mgr, &store, &id, &cfg, &sum).await.unwrap();
        let c = mgr.get(&id).await.unwrap().lock().await.clone();
        assert_eq!(c.messages.len(), n1);
        assert!(c.active_summary.is_some());
        let _ = second;
    }

    /// Oversized tool results count toward the trigger (no silent drop by
    /// arbitrary truncation): a 300 KiB tool dump trips the threshold.
    #[test]
    fn oversized_tool_output_counts() {
        let big = "x".repeat(300 * 1024);
        let p = PromptParts {
            system: String::new(),
            global_context: String::new(),
            history: vec![("tool".into(), big)],
            tool_schemas_chars: 0,
            tool_results_chars: 0,
            memory_chars: 0,
            skill_chars: 0,
        };
        assert!(p.should_compress(&CompressionConfig::default()));
        assert!(p.total_estimate() > 40_000);
    }

    #[tokio::test]
    async fn skips_when_nothing_compressible() {
        let mgr = remy_core::ConversationManager::new();
        let store = remy_store::Store::open_memory().unwrap();
        let id = mgr.create("t", "p", "m").await;
        mgr.get(&id)
            .await
            .unwrap()
            .lock()
            .await
            .push(remy_core::Message::user("short"));
        let cfg = CompressionConfig {
            protected_recent: 10,
            ..CompressionConfig::default()
        };
        let out = auto_compress(
            &mgr,
            &store,
            &id,
            &cfg,
            &FallbackSummarizer { max_items: 5 },
        )
        .await
        .unwrap();
        assert!(matches!(out, AutoCompressOutcome::Skipped { .. }));
    }
}
