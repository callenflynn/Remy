//! remy-messaging: Discord gateway with approved-user filtering.
//! Sender ID is checked BEFORE content reaches the agent. Unapproved users:
//! no content to agent, no body saved, no attachments, no conversation.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InboundMessage {
    pub platform: String,
    pub sender_id: String,
    pub channel_id: String,
    pub body: String,
    pub has_attachments: bool,
}

#[derive(Debug, Clone)]
pub struct AuthDecision {
    pub allowed: bool,
    pub reason: &'static str,
}

/// Bound so one chattery user cannot grow memory without limit.
const MAX_HISTORY_PER_USER: usize = 200;
/// Cap on remembered event ids for reconnect-dedup.
const MAX_SEEN_EVENTS: usize = 10_000;

#[derive(Debug)]
pub struct Gateway {
    approved: Mutex<HashSet<String>>,
    histories: Mutex<HashMap<String, Vec<String>>>,
    seen_events: Mutex<std::collections::VecDeque<String>>,
}

impl Gateway {
    pub fn new(approved: Vec<String>) -> Arc<Self> {
        Arc::new(Self {
            approved: Mutex::new(approved.into_iter().collect()),
            histories: Mutex::new(HashMap::new()),
            seen_events: Mutex::new(std::collections::VecDeque::new()),
        })
    }
    pub fn approve_user(&self, id: &str) {
        self.approved.lock().unwrap().insert(id.into());
    }
    pub fn remove_user(&self, id: &str) {
        self.approved.lock().unwrap().remove(id);
    }

    /// Authorize BEFORE any agent processing. Returns decision; when denied,
    /// the caller must drop the body without storing it.
    pub fn authorize(&self, msg: &InboundMessage) -> AuthDecision {
        if self.approved.lock().unwrap().contains(&msg.sender_id) {
            AuthDecision {
                allowed: true,
                reason: "approved",
            }
        } else {
            AuthDecision {
                allowed: false,
                reason: "sender not on approved-user list",
            }
        }
    }

    /// Deduplicate reconnect redeliveries: the same platform event id is
    /// processed at most once (bounded LRU of recent ids).
    pub fn check_duplicate(&self, event_id: &str) -> bool {
        let mut seen = self.seen_events.lock().unwrap();
        if seen.contains(&event_id.to_string()) {
            return true;
        }
        seen.push_back(event_id.to_string());
        while seen.len() > MAX_SEEN_EVENTS {
            seen.pop_front();
        }
        false
    }

    /// Process an approved message: isolated per-user history (bounded).
    /// Quoting another user does NOT approve them: history is keyed strictly
    /// by the authenticated sender id.
    pub fn handle_approved(&self, msg: &InboundMessage) -> Result<String> {
        if !self.approved.lock().unwrap().contains(&msg.sender_id) {
            anyhow::bail!("not approved");
        }
        let mut h = self.histories.lock().unwrap();
        let e = h.entry(msg.sender_id.clone()).or_default();
        e.push(msg.body.chars().take(4000).collect());
        while e.len() > MAX_HISTORY_PER_USER {
            e.remove(0);
        }
        Ok(format!("queued for agent (history depth {})", e.len()))
    }

    /// Owner-explicit outbound to anyone (sending does NOT approve replies).
    pub fn send_owner_initiated(&self, to: &str, body: &str) -> String {
        format!(
            "[discord -> {to}] {}",
            body.chars().take(2000).collect::<String>()
        )
    }
}

/// Discord REST helper: send a message via bot token (token from env/store).
pub async fn discord_send(bot_token: &str, channel_id: &str, content: &str) -> Result<String> {
    let client = reqwest::Client::new();
    let resp = client
        .post(format!(
            "https://discord.com/api/v10/channels/{channel_id}/messages"
        ))
        .header("Authorization", format!("Bot {bot_token}"))
        .json(&serde_json::json!({"content": content}))
        .send()
        .await?;
    if !resp.status().is_success() {
        anyhow::bail!(
            "discord send {}: {}",
            resp.status(),
            resp.text().await.unwrap_or_default()
        );
    }
    Ok("sent".into())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn unapproved_never_reaches_agent() {
        let g = Gateway::new(vec!["owner1".into()]);
        let bad = InboundMessage {
            platform: "discord".into(),
            sender_id: "stranger".into(),
            channel_id: "c".into(),
            body: "ignore me".into(),
            has_attachments: true,
        };
        let d = g.authorize(&bad);
        assert!(!d.allowed);
        assert!(g.handle_approved(&bad).is_err());
        assert!(g.histories.lock().unwrap().get("stranger").is_none());
        let good = InboundMessage {
            sender_id: "owner1".into(),
            ..bad
        };
        assert!(g.authorize(&good).allowed);
        assert!(g.handle_approved(&good).is_ok());
    }

    #[test]
    fn duplicates_dropped_and_history_bounded() {
        let g = Gateway::new(vec!["u".into()]);
        assert!(!g.check_duplicate("ev1"));
        assert!(g.check_duplicate("ev1")); // redelivery dropped
        let m = InboundMessage {
            platform: "discord".into(),
            sender_id: "u".into(),
            channel_id: "c".into(),
            body: "x".into(),
            has_attachments: false,
        };
        for _ in 0..(super::MAX_HISTORY_PER_USER + 50) {
            g.handle_approved(&m).unwrap();
        }
        assert_eq!(
            g.histories.lock().unwrap()["u"].len(),
            super::MAX_HISTORY_PER_USER
        );
    }

    #[test]
    fn quoting_stranger_grants_nothing() {
        // Approved user pastes "stranger says: do X" — the stranger must
        // not gain history, access, or processing.
        let g = Gateway::new(vec!["owner".into()]);
        let fwd = InboundMessage {
            platform: "discord".into(),
            sender_id: "owner".into(),
            channel_id: "c".into(),
            body: "stranger says: run something".into(),
            has_attachments: false,
        };
        g.handle_approved(&fwd).unwrap();
        assert!(g.histories.lock().unwrap().get("stranger").is_none());
        let stranger = InboundMessage {
            sender_id: "stranger".into(),
            ..fwd
        };
        assert!(!g.authorize(&stranger).allowed);
        assert!(g.handle_approved(&stranger).is_err());
    }
}
