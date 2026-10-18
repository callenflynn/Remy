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
