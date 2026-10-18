//! Persistent, independent conversations with per-conversation locks.

use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::Arc;
use tokio::sync::{Mutex, RwLock};
use uuid::Uuid;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub id: String,
    pub role: Role,
    pub content: String,
    #[serde(default)]
    pub tool_call_id: Option<String>,
    #[serde(default)]
    pub tool_name: Option<String>,
    pub created_at: DateTime<Utc>,
    /// True while a tool call is unresolved; compressor must preserve it.
    #[serde(default)]
    pub pending: bool,
}

impl Message {
    pub fn user(content: impl Into<String>) -> Self {
        Self {
            id: Uuid::new_v4().to_string(),
            role: Role::User,
            content: content.into(),
            tool_call_id: None,
            tool_name: None,
            created_at: Utc::now(),
            pending: false,
        }
    }
    pub fn assistant(content: impl Into<String>) -> Self {
        Self {
            id: Uuid::new_v4().to_string(),
            role: Role::Assistant,
            content: content.into(),
            tool_call_id: None,
            tool_name: None,
            created_at: Utc::now(),
            pending: false,
        }
    }
    pub fn system(content: impl Into<String>) -> Self {
        Self {
            id: Uuid::new_v4().to_string(),
            role: Role::System,
            content: content.into(),
            tool_call_id: None,
            tool_name: None,
            created_at: Utc::now(),
            pending: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Conversation {
    pub id: String,
    pub title: String,
    pub model: String,
    pub provider: String,
    pub messages: Vec<Message>,
    pub active_summary: Option<String>,
    pub created_at: DateTime<Utc>,
    pub updated_at: DateTime<Utc>,
}

impl Conversation {
    pub fn new(
        title: impl Into<String>,
        provider: impl Into<String>,
        model: impl Into<String>,
    ) -> Self {
        let now = Utc::now();
        Self {
            id: Uuid::new_v4().to_string(),
            title: title.into(),
            model: model.into(),
            provider: provider.into(),
            messages: Vec::new(),
            active_summary: None,
            created_at: now,
            updated_at: now,
        }
    }
    /// In-memory bound so long sessions cannot accumulate RAM without
    /// limit. SQLite (`remy-store`) is the durable record; once persisted,
    /// dropping the oldest *non-pending, non-system* messages here is safe.
    /// Pending tool state is never dropped.
    pub const MAX_MESSAGES: usize = 20_000;

    pub fn push(&mut self, m: Message) {
        self.messages.push(m);
        self.updated_at = Utc::now();
        if self.messages.len() > Self::MAX_MESSAGES {
            let overflow = self.messages.len() - Self::MAX_MESSAGES;
            let mut dropped = 0;
            self.messages.retain(|msg| {
                if dropped < overflow && !msg.pending && !matches!(msg.role, Role::System) {
                    dropped += 1;
                    false
                } else {
                    true
                }
            });
        }
    }
    pub fn has_pending(&self) -> bool {
        self.messages.iter().any(|m| m.pending)
    }
}

/// In-process manager; persistence is handled by remy-store. One lock per
/// conversation so compression of A never blocks chat B.
#[derive(Debug, Default)]
pub struct ConversationManager {
    inner: RwLock<HashMap<String, Arc<Mutex<Conversation>>>>,
}

impl ConversationManager {
    pub fn new() -> Self {
        Self::default()
    }
    pub async fn create(&self, title: &str, provider: &str, model: &str) -> String {
        let c = Conversation::new(title, provider, model);
        let id = c.id.clone();
        self.inner
            .write()
            .await
            .insert(id.clone(), Arc::new(Mutex::new(c)));
        id
    }
    pub async fn get(&self, id: &str) -> Option<Arc<Mutex<Conversation>>> {
        self.inner.read().await.get(id).cloned()
    }
    pub async fn list_ids(&self) -> Vec<String> {
        self.inner.read().await.keys().cloned().collect()
    }
    pub async fn rename(&self, id: &str, title: &str) -> bool {
        if let Some(c) = self.get(id).await {
            c.lock().await.title = title.to_string();
            true
        } else {
            false
        }
    }
    pub async fn delete(&self, id: &str) -> bool {
        self.inner.write().await.remove(id).is_some()
    }
    pub async fn insert(&self, c: Conversation) {
        self.inner
            .write()
            .await
            .insert(c.id.clone(), Arc::new(Mutex::new(c)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn independent_locks() {
        let m = ConversationManager::new();
        let a = m.create("a", "openai", "gpt-4o").await;
        let b = m.create("b", "openai", "gpt-4o").await;
        assert_ne!(a, b);
        let ca = m.get(&a).await.unwrap();
        ca.lock().await.push(Message::user("hi"));
        assert!(m.get(&b).await.unwrap().lock().await.messages.is_empty());
    }

    #[tokio::test]
    async fn rename_and_delete() {
        let m = ConversationManager::new();
        let a = m.create("a", "openai", "gpt-4o").await;
        assert!(m.rename(&a, "renamed").await);
        assert!(!m.rename("missing", "x").await);
        assert_eq!(m.get(&a).await.unwrap().lock().await.title, "renamed");
        assert!(m.delete(&a).await);
        assert!(!m.delete(&a).await);
        assert!(m.get(&a).await.is_none());
    }

    #[test]
    fn message_cap_preserves_pending_and_system() {
        let mut c = Conversation::new("t", "p", "m");
        let mut sys = Message::system("sys");
        let _ = &mut sys;
        c.push(sys);
        for i in 0..(Conversation::MAX_MESSAGES + 100) {
            let mut msg = Message::user(format!("m{i}"));
            if i == 50 {
                msg.pending = true;
                msg.tool_call_id = Some("tc-keep".into());
            }
            c.push(msg);
        }
        assert_eq!(c.messages.len(), Conversation::MAX_MESSAGES);
        assert!(c
            .messages
            .iter()
            .any(|m| m.tool_call_id.as_deref() == Some("tc-keep")));
        assert!(c.messages.iter().any(|m| matches!(m.role, Role::System)));
        // Newest messages survive the cap.
        assert!(c
            .messages
            .last()
            .unwrap()
            .content
            .contains(&format!("m{}", Conversation::MAX_MESSAGES + 99)));
    }
}
