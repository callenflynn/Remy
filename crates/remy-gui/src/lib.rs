//! remy-gui: native GUI state over the SAME engine as the TUI.
//! Sidebar chats, streaming view, selectors, context meter, compression
//! events, memory graph browser, vault picker, approvals, diagnostics,
//! light/dark themes. Rendering backend: Iced (native, no Electron).

use anyhow::Result;
use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum Theme {
    Light,
    Dark,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GuiState {
    pub active_conversation: Option<String>,
    pub conversations: Vec<GuiConversation>,
    pub context_used: u32,
    pub context_threshold: u32,
    pub compression_enabled: bool,
    pub compression_events: Vec<String>,
    pub approvals: Vec<String>,
    pub theme: Theme,
    pub status: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GuiConversation {
    pub id: String,
    pub title: String,
    pub streaming: bool,
}

impl Default for GuiState {
    fn default() -> Self {
        Self {
            active_conversation: None,
            conversations: vec![],
            context_used: 0,
            context_threshold: 40_000,
            compression_enabled: true,
            compression_events: vec![],
            approvals: vec![],
            theme: Theme::Dark,
            status: "ready".into(),
        }
    }
}

impl GuiState {
    /// 0.0..1.0 context meter for the sidebar indicator.
    pub fn context_fraction(&self) -> f32 {
        if self.context_threshold == 0 {
            0.0
        } else {
            (self.context_used as f32 / self.context_threshold as f32).min(1.0)
        }
    }
    pub fn warn(&self) -> bool {
        self.context_fraction() > 0.8
    }
}

/// Iced application wiring lives here in the full build. This crate exposes
/// pure state + message flow so the GUI is testable without a display; the
/// binary enables the `iced` renderer (see packaging notes).
#[derive(Debug, Clone)]
pub enum GuiMsg {
    SelectConversation(String),
    NewConversation,
    SendMessage(String),
    CompressNow,
    Approve(String),
    Deny(String),
    SetTheme(Theme),
    Tick,
}

pub fn update(mut st: GuiState, msg: GuiMsg) -> GuiState {
    match msg {
        GuiMsg::SelectConversation(id) => {
            st.active_conversation = Some(id);
        }
        GuiMsg::NewConversation => {
            let id = uuid_simple();
            st.conversations.push(GuiConversation {
                id: id.clone(),
                title: "New chat".into(),
                streaming: false,
            });
            st.active_conversation = Some(id);
        }
        GuiMsg::SendMessage(_) => {
            st.status = "streaming...".into();
        }
        GuiMsg::CompressNow => {
            st.compression_events
                .push("manual compression requested".into());
        }
        GuiMsg::Approve(id) => {
            st.approvals.retain(|a| a != &id);
        }
        GuiMsg::Deny(id) => {
            st.approvals.retain(|a| a != &id);
        }
        GuiMsg::SetTheme(t) => {
            st.theme = t;
        }
        GuiMsg::Tick => {}
    }
    st
}

fn uuid_simple() -> String {
    use std::time::{SystemTime, UNIX_EPOCH};
    let n = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.subsec_nanos())
        .unwrap_or(0);
    format!("chat-{n}")
}

pub async fn run_headless(_st: GuiState) -> Result<()> {
    Ok(())
}

#[cfg(feature = "display")]
pub mod display;

/// One conversation row for the sidebar.
#[derive(Debug, Clone)]
pub struct ConvView {
    pub id: String,
    pub title: String,
    pub provider: String,
    pub model: String,
}

/// One transcript line.
#[derive(Debug, Clone)]
pub struct MsgView {
    pub role: String, // "user" | "assistant" | "tool"
    pub text: String,
}

/// One pending approval for the popup.
#[derive(Debug, Clone)]
pub struct ApprovalView {
    pub id: String,
    pub tool: String,
    pub args: String,
    pub target: String,
}

/// Diagnostics + settings state for the settings page.
#[derive(Debug, Clone)]
pub struct StatusView {
    pub provider: String,
    pub model: String,
    pub compression: bool,
    pub threshold_tokens: u32,
    pub update: String,
    /// Update channel (`stable`|`nightly`), latest known tag/SHA, and
    /// whether the last check found an update.
    pub update_channel: String,
    pub update_latest: String,
    pub update_available: bool,
}

/// Analytics landing page data, driven by persisted usage events.
/// Empty histories yield zeroed metrics (meaningful empty state, never
/// fabricated numbers).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DashboardView {
    pub tokens: i64,
    pub cost_cents: i64,
    pub cost_estimated: bool,
    pub requests: usize,
    pub avg_latency_ms: i64,
    pub by_model: Vec<(String, i64)>,
    pub heatmap: Vec<(String, i64)>,
    pub series: Vec<(String, i64, i64)>,
}

/// Settings for orchestration/routing/budgets/learning/plugins/recovery.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OrchSettings {
    pub orchestration_enabled: bool,
    pub auto_routing: bool,
    pub max_parallel: usize,
    pub run_budget_cents: i64,
    pub conversation_budget_cents: i64,
    pub learning_enabled: bool,
}

/// The engine surface the native GUI drives. Implemented by the CLI
/// backend over the SAME engine, store, queue, and providers as the TUI —
/// the GUI holds no agent state of its own.
#[async_trait::async_trait]
pub trait GuiEngine: Send + Sync {
    async fn convs(&self) -> Result<Vec<ConvView>>;
    async fn history(&self, id: &str) -> Result<Vec<MsgView>>;
    /// Send a message (new user text) or continue the turn (None) after an
    /// approval decision. Returns the turn result text.
    async fn send(&self, conv: Option<String>, text: Option<String>) -> Result<String>;
    async fn approvals(&self) -> Result<Vec<ApprovalView>>;
    async fn approve(&self, id: &str) -> Result<()>;
    async fn deny(&self, id: &str) -> Result<()>;
    async fn new_conv(&self) -> Result<String>;
    async fn delete_conv(&self, id: &str) -> Result<()>;
    async fn rename_conv(&self, id: &str, title: &str) -> Result<()>;
    async fn status(&self) -> Result<StatusView>;
    async fn set_compression(&self, on: bool) -> Result<()>;
    async fn set_model(&self, provider: &str, model: &str) -> Result<()>;
    /// Current update channel (`stable`|`nightly`).
    async fn update_channel(&self) -> Result<String>;
    /// Switch channel. Never touches the installed binary. Returns the
    /// transition report; on a would-downgrade switch it FAILS with a
    /// message starting `DOWNGRADE_CONFIRM:` unless `confirm` is true —
    /// the GUI surfaces a second confirm button for that case.
    async fn set_update_channel(&self, channel: &str, confirm: bool) -> Result<String>;
    /// Check the current channel now; returns the summary and refreshes
    /// the persisted status the settings page shows.
    async fn update_check(&self) -> Result<String>;
    /// Analytics dashboard: real persisted usage. `metric` is
    /// requests|tokens|cost. Empty history -> zeroed view.
    async fn dashboard(
        &self,
        metric: &str,
        from: Option<String>,
        to: Option<String>,
    ) -> Result<DashboardView>;
    /// Current orchestration/routing/budget/learning settings.
    async fn orch_settings(&self) -> Result<OrchSettings>;
    /// Toggle multi-agent orchestration (default OFF). False restores
    /// single-agent path; running coordinated tasks can be cancelled.
    async fn set_orchestration(&self, on: bool) -> Result<()>;
    /// Toggle automatic model routing (default OFF). OFF always uses the
    /// default model; no heuristic substitution.
    async fn set_routing(&self, on: bool) -> Result<()>;
    /// The primary agent's own name (empty = never onboarded).
    async fn agent_name(&self) -> Result<String>;
    /// Validate + persist a new primary name. Applies to future
    /// conversations; history is untouched.
    async fn set_agent_name(&self, name: &str) -> Result<()>;
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn meter_and_new_chat() {
        let st = GuiState {
            context_used: 36_000,
            ..GuiState::default()
        };
        assert!(st.warn());
        let st2 = update(st, GuiMsg::NewConversation);
        assert!(st2.active_conversation.is_some());
    }
}
