//! remy-store: SQLite persistence (rusqlite, FTS5). No secrets in rows.

use anyhow::{Context, Result};
use chrono::{DateTime, Utc};
use rusqlite::{params, Connection, OptionalExtension};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

pub mod schema {
    pub const MIGRATIONS: &[&str] = &[
        "CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY, title TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES conversations(id), role TEXT NOT NULL, content TEXT NOT NULL, tool_call_id TEXT, tool_name TEXT, pending INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL)",
        "CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conversation_id)",
        "CREATE TABLE IF NOT EXISTS compression_events(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, before_tokens INTEGER NOT NULL, after_tokens INTEGER NOT NULL, summary TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS tool_calls(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, name TEXT NOT NULL, args TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS subagents(id TEXT PRIMARY KEY, parent_conversation TEXT NOT NULL, task TEXT NOT NULL, status TEXT NOT NULL, result TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, tool TEXT NOT NULL, args TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, name TEXT NOT NULL, schedule TEXT NOT NULL, task TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, last_run TEXT, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS skills(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, description TEXT NOT NULL, path TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS usage_records(id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, created_at TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS audit_events(id TEXT PRIMARY KEY, kind TEXT NOT NULL, detail TEXT NOT NULL, created_at TEXT NOT NULL)",
        "CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(path, title, body)",
    ];
}

/// One chat message to persist (keeps the call signature small). Behaves like a struct update: all fields required unless Option.
#[derive(Debug, Clone)]
pub struct NewMessage<'a> {
    pub id: &'a str,
    pub conv: &'a str,
    pub role: &'a str,
    pub content: &'a str,
    pub tool_call_id: Option<&'a str>,
    pub tool_name: Option<&'a str>,
    pub pending: bool,
    pub now: &'a DateTime<Utc>,
}

/// One row of the conversation list: (id, title, provider, model).
pub type ConversationRow = (String, String, String, String);
/// One loaded message: (id, role, content, tool_call_id, tool_name, pending, created_at).
pub type LoadedMessage = (
    String,
    String,
    String,
    Option<String>,
    Option<String>,
    bool,
    String,
);
/// One persisted job: (id, name, schedule, task, enabled, last_run).
pub type JobRow = (String, String, String, String, bool, Option<String>);
/// Latest compression checkpoint: (id, before_tokens, after_tokens, summary).
pub type CompressionCheckpoint = (String, i64, i64, String);
/// One imported message: (id, role, content, tool_call_id, tool_name).
pub type ImportedMessage = (String, String, String, Option<String>, Option<String>);

#[derive(Debug, Clone)]
pub struct Store {
    conn: Arc<Mutex<Connection>>,
    pub path: PathBuf,
}

impl Store {
    pub fn open(path: &Path) -> Result<Self> {
        if let Some(p) = path.parent() {
            std::fs::create_dir_all(p)?;
        }
        let conn =
            Connection::open(path).with_context(|| format!("open sqlite {}", path.display()))?;
        let s = Self {
            conn: Arc::new(Mutex::new(conn)),
            path: path.to_path_buf(),
        };
        s.migrate()?;
        Ok(s)
    }
    pub fn open_memory() -> Result<Self> {
        let conn = Connection::open_in_memory()?;
        let s = Self {
            conn: Arc::new(Mutex::new(conn)),
            path: PathBuf::from(":memory:"),
        };
        s.migrate()?;
        Ok(s)
    }
    pub fn migrate(&self) -> Result<()> {
        let c = self.conn.lock().unwrap();
        for m in schema::MIGRATIONS {
            c.execute_batch(m)?;
        }
        // session search FTS over messages (best-effort, separate from notes_fts)
        let _ = c.execute_batch(
            "CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(conversation_id, content)",
        );
        Ok(())
    }

    pub fn save_conversation(
        &self,
        id: &str,
        title: &str,
        provider: &str,
        model: &str,
        now: &DateTime<Utc>,
    ) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("INSERT INTO conversations(id,title,provider,model,created_at,updated_at) VALUES(?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated_at=excluded.updated_at",
            params![id, title, provider, model, now.to_rfc3339(), now.to_rfc3339()])?;
        Ok(())
    }

    pub fn save_message(&self, m: &NewMessage) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("INSERT OR REPLACE INTO messages(id,conversation_id,role,content,tool_call_id,tool_name,pending,created_at) VALUES(?,?,?,?,?,?,?,?)",
            params![m.id, m.conv, m.role, m.content, m.tool_call_id, m.tool_name, m.pending as i32, m.now.to_rfc3339()])?;
        let _ = c.execute(
            "INSERT INTO messages_fts(conversation_id, content) VALUES(?,?)",
            params![m.conv, m.content],
        );
        Ok(())
    }

    /// Original history is NEVER deleted by compression; summaries are checkpoints.
    pub fn record_compression(
        &self,
        id: &str,
        conv: &str,
        before: i64,
        after: i64,
        summary: &str,
    ) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("INSERT INTO compression_events(id,conversation_id,before_tokens,after_tokens,summary,created_at) VALUES(?,?,?,?,?,?)",
            params![id, conv, before, after, summary, Utc::now().to_rfc3339()])?;
        Ok(())
    }

    /// All conversations for listing / switching / export. Ordered by update time.
    pub fn list_conversations(&self) -> Result<Vec<ConversationRow>> {
        let c = self.conn.lock().unwrap();
        let mut st = c.prepare(
            "SELECT id, title, provider, model FROM conversations ORDER BY updated_at DESC",
        )?;
        let rows: Vec<ConversationRow> = st
            .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))?
            .filter_map(|r| r.ok())
            .collect();
        Ok(rows)
    }

    /// Full message history for restart recovery, in creation order.
    pub fn load_messages(&self, conv: &str) -> Result<Vec<LoadedMessage>> {
        let c = self.conn.lock().unwrap();
        let mut st = c.prepare(
            "SELECT id, role, content, tool_call_id, tool_name, pending, created_at FROM messages WHERE conversation_id=? ORDER BY created_at, rowid",
        )?;
        let rows: Vec<LoadedMessage> = st
            .query_map(params![conv], |r| {
                Ok((
                    r.get(0)?,
                    r.get(1)?,
                    r.get(2)?,
                    r.get(3)?,
                    r.get(4)?,
                    r.get::<_, i64>(5)? != 0,
                    r.get(6)?,
                ))
            })?
            .filter_map(|r| r.ok())
            .collect();
        Ok(rows)
    }

    pub fn rename_conversation(&self, id: &str, title: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        let n = c.execute(
            "UPDATE conversations SET title=?, updated_at=? WHERE id=?",
            params![title, Utc::now().to_rfc3339(), id],
        )?;
        if n == 0 {
            anyhow::bail!("unknown conversation");
        }
        Ok(())
    }

    /// Delete conversation + messages + FTS rows. Checkpoints/summaries stay.
    pub fn delete_conversation(&self, id: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("DELETE FROM messages WHERE conversation_id=?", params![id])?;
        c.execute(
            "DELETE FROM messages_fts WHERE conversation_id=?",
            params![id],
        )?;
        let n = c.execute("DELETE FROM conversations WHERE id=?", params![id])?;
        if n == 0 {
            anyhow::bail!("unknown conversation");
        }
        Ok(())
    }

    /// Latest compression checkpoint for status views and restore.
    pub fn latest_compression(&self, conv: &str) -> Result<Option<CompressionCheckpoint>> {
        let c = self.conn.lock().unwrap();
        let mut st = c.prepare(
            "SELECT id, before_tokens, after_tokens, summary FROM compression_events WHERE conversation_id=? ORDER BY created_at DESC LIMIT 1",
        )?;
        let row: Option<CompressionCheckpoint> = st
            .query_map(params![conv], |r| {
                Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?))
            })?
            .filter_map(|r| r.ok())
            .next();
        Ok(row)
    }

    pub fn message_count(&self, conv: &str) -> Result<i64> {
        let c = self.conn.lock().unwrap();
        Ok(c.query_row(
            "SELECT COUNT(*) FROM messages WHERE conversation_id=?",
            params![conv],
            |r| r.get(0),
        )?)
    }

    pub fn search_sessions(&self, query: &str, limit: i64) -> Result<Vec<(String, String)>> {
        let c = self.conn.lock().unwrap();
        let mut st = c.prepare(
            "SELECT conversation_id, content FROM messages_fts WHERE messages_fts MATCH ? LIMIT ?",
        )?;
        let rows: Vec<(String, String)> = st
            .query_map(params![query, limit], |r| Ok((r.get(0)?, r.get(1)?)))?
            .filter_map(|r| r.ok())
            .collect();
        Ok(rows)
    }

    pub fn audit(&self, kind: &str, detail: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute(
            "INSERT INTO audit_events(id,kind,detail,created_at) VALUES(?,?,?,?)",
            params![
                uuid::Uuid::new_v4().to_string(),
                kind,
                detail,
                Utc::now().to_rfc3339()
            ],
        )?;
        Ok(())
    }

    pub fn get_audit(&self, limit: i64) -> Result<Vec<(String, String)>> {
        let c = self.conn.lock().unwrap();
        let mut st =
            c.prepare("SELECT kind, detail FROM audit_events ORDER BY created_at DESC LIMIT ?")?;
        let rows: Vec<(String, String)> = st
            .query_map(params![limit], |r| Ok((r.get(0)?, r.get(1)?)))?
            .filter_map(|r| r.ok())
            .collect();
        Ok(rows)
    }

    pub fn upsert_note_fts(&self, path: &str, title: &str, body: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("DELETE FROM notes_fts WHERE path=?", params![path])?;
        c.execute(
            "INSERT INTO notes_fts(path,title,body) VALUES(?,?,?)",
            params![path, title, body],
        )?;
        Ok(())
    }

    pub fn search_notes(&self, query: &str, limit: i64) -> Result<Vec<(String, String)>> {
        let c = self.conn.lock().unwrap();
        // Fallback to LIKE when FTS syntax fails on user input.
        let fts: Result<Vec<(String, String)>> = (|| {
            let mut st =
                c.prepare("SELECT path, title FROM notes_fts WHERE notes_fts MATCH ? LIMIT ?")?;
            let rows: Vec<(String, String)> = st
                .query_map(params![query, limit], |r| Ok((r.get(0)?, r.get(1)?)))?
                .filter_map(|r| r.ok())
                .collect();
            Ok(rows)
        })();
        if let Ok(v) = fts {
            if !v.is_empty() {
                return Ok(v);
            }
        }
        let like: String = format!(
            "%{}%",
            query
                .chars()
                .filter(|c| *c != '%' && *c != '_')
                .collect::<String>()
        );
        let mut st = c.prepare(
            "SELECT path, title FROM notes_fts WHERE body LIKE ? OR title LIKE ? LIMIT ?",
        )?;
        let rows: Vec<(String, String)> = st
            .query_map(params![like, like, limit], |r| Ok((r.get(0)?, r.get(1)?)))?
            .filter_map(|r| r.ok())
            .collect();
        Ok(rows)
    }

    pub fn record_usage(
        &self,
        conv: &str,
        provider: &str,
        model: &str,
        input: i64,
        output: i64,
    ) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("INSERT INTO usage_records(id,conversation_id,provider,model,input_tokens,output_tokens,created_at) VALUES(?,?,?,?,?,?,?)",
            params![uuid::Uuid::new_v4().to_string(), conv, provider, model, input, output, Utc::now().to_rfc3339()])?;
        Ok(())
    }

    /// Persist a scheduled job so `jobs add` survives restarts (recovery).
    pub fn insert_job(&self, id: &str, name: &str, schedule: &str, task: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute(
            "INSERT OR REPLACE INTO jobs(id,name,schedule,task,enabled,created_at) VALUES(?,?,?,?,1,?)",
            params![id, name, schedule, task, Utc::now().to_rfc3339()],
        )?;
        Ok(())
    }

    pub fn list_jobs(&self) -> Result<Vec<JobRow>> {
        let c = self.conn.lock().unwrap();
        let mut st = c.prepare(
            "SELECT id, name, schedule, task, enabled, last_run FROM jobs ORDER BY name",
        )?;
        let rows: Vec<JobRow> = st
            .query_map([], |r| {
                Ok((
                    r.get(0)?,
                    r.get(1)?,
                    r.get(2)?,
                    r.get(3)?,
                    r.get::<_, i64>(4)? != 0,
                    r.get(5)?,
                ))
            })?
            .filter_map(|r| r.ok())
            .collect();
        Ok(rows)
    }

    pub fn set_job_run(&self, id: &str, status: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        c.execute("UPDATE jobs SET last_run=? WHERE id=?", params![status, id])?;
        Ok(())
    }

    pub fn remove_job(&self, id: &str) -> Result<()> {
        let c = self.conn.lock().unwrap();
        let n = c.execute("DELETE FROM jobs WHERE id=?", params![id])?;
        if n == 0 {
            anyhow::bail!("unknown job");
        }
        Ok(())
    }

    /// Export one conversation (metadata + messages) as JSON for backup.
    pub fn export_conversation(&self, id: &str) -> Result<String> {
        let convs = self.list_conversations();
        let meta = convs?
            .into_iter()
            .find(|(cid, _, _, _)| cid == id)
            .ok_or_else(|| anyhow::anyhow!("unknown conversation"))?;
        let msgs = self.load_messages(id)?;
        Ok(serde_json::to_string_pretty(&serde_json::json!({
            "id": meta.0, "title": meta.1, "provider": meta.2, "model": meta.3,
            "messages": msgs.iter().map(|m| serde_json::json!({
                "id": m.0, "role": m.1, "content": m.2,
                "tool_call_id": m.3, "tool_name": m.4,
                "pending": m.5, "created_at": m.6,
            })).collect::<Vec<_>>(),
        }))?)
    }

    /// Import a JSON export. Pending flags are cleared (interrupted work
    /// must never resume as executable); history is otherwise preserved.
    pub fn import_conversation(&self, json: &str) -> Result<String> {
        let v: serde_json::Value = serde_json::from_str(json)?;
        let id = v["id"].as_str().unwrap_or("");
        if id.is_empty() {
            anyhow::bail!("export missing id");
        }
        let now = Utc::now();
        self.save_conversation(
            id,
            v["title"].as_str().unwrap_or("imported"),
            v["provider"].as_str().unwrap_or("openai"),
            v["model"].as_str().unwrap_or(""),
            &now,
        )?;
        // Preserve tool-call/result pairing; only pending flags are cleared.
        let owned: Vec<ImportedMessage> = v["messages"]
            .as_array()
            .cloned()
            .unwrap_or_default()
            .iter()
            .map(|m| {
                (
                    m["id"].as_str().unwrap_or("m").to_string(),
                    m["role"].as_str().unwrap_or("user").to_string(),
                    m["content"].as_str().unwrap_or("").to_string(),
                    m["tool_call_id"].as_str().map(|s| s.to_string()),
                    m["tool_name"].as_str().map(|s| s.to_string()),
                )
            })
            .collect();
        for (mid, role, content, tcid, tname) in &owned {
            self.save_message(&NewMessage {
                id: mid,
                conv: id,
                role,
                content,
                tool_call_id: tcid.as_deref(),
                tool_name: tname.as_deref(),
                pending: false,
                now: &now,
            })?;
        }
        Ok(id.to_string())
    }

    pub fn total_usage(&self) -> Result<(i64, i64)> {
        let c = self.conn.lock().unwrap();
        let r: (Option<i64>, Option<i64>) = c
            .query_row(
                "SELECT SUM(input_tokens), SUM(output_tokens) FROM usage_records",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .optional()?
            .unwrap_or((None, None));
        Ok((r.0.unwrap_or(0), r.1.unwrap_or(0)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn history_survives_compression_record() {
        let s = Store::open_memory().unwrap();
        let now = Utc::now();
        s.save_conversation("c1", "t", "p", "m", &now).unwrap();
        s.save_message(&NewMessage {
            id: "m1",
            conv: "c1",
            role: "user",
            content: "hello world",
            tool_call_id: None,
            tool_name: None,
            pending: false,
            now: &now,
        })
        .unwrap();
        s.record_compression("e1", "c1", 50000, 12000, "summary")
            .unwrap();
        assert_eq!(s.message_count("c1").unwrap(), 1);
        assert!(!s.search_sessions("hello", 10).unwrap().is_empty());
    }

    #[test]
    fn conversations_roundtrip_rename_delete() {
        let s = Store::open_memory().unwrap();
        let now = Utc::now();
        s.save_conversation("c1", "first", "p", "m", &now).unwrap();
        s.save_conversation("c2", "second", "p", "m", &now).unwrap();
        assert_eq!(s.list_conversations().unwrap().len(), 2);
        s.rename_conversation("c1", "renamed").unwrap();
        assert!(s
            .list_conversations()
            .unwrap()
            .iter()
            .any(|c| c.0 == "c1" && c.1 == "renamed"));
        assert!(s.rename_conversation("missing", "x").is_err());
        s.save_message(&NewMessage {
            id: "m1",
            conv: "c1",
            role: "user",
            content: "persist me",
            tool_call_id: None,
            tool_name: None,
            pending: false,
            now: &now,
        })
        .unwrap();
        let loaded = s.load_messages("c1").unwrap();
        assert_eq!(loaded.len(), 1);
        assert_eq!(loaded[0].2, "persist me");
        // Export/import preserves history but clears pending (no resume-as-executable).
        s.save_message(&NewMessage {
            id: "m2",
            conv: "c1",
            role: "assistant",
            content: "tool: x",
            tool_call_id: Some("tc1"),
            tool_name: Some("x"),
            pending: true,
            now: &now,
        })
        .unwrap();
        let json = s.export_conversation("c1").unwrap();
        s.delete_conversation("c1").unwrap();
        assert_eq!(s.message_count("c1").unwrap(), 0);
        assert!(s.delete_conversation("c1").is_err());
        let id = s.import_conversation(&json).unwrap();
        assert_eq!(id, "c1");
        let reloaded = s.load_messages("c1").unwrap();
        assert_eq!(reloaded.len(), 2);
        assert!(reloaded.iter().all(|m| !m.5)); // pending cleared
        assert!(reloaded.iter().any(|m| m.3.as_deref() == Some("tc1"))); // pairing kept
        assert!(s.import_conversation("not json").is_err());
    }

    #[test]
    fn jobs_persist() {
        let s = Store::open_memory().unwrap();
        s.insert_job("j1", "review", "daily 02:00", "do review")
            .unwrap();
        let jobs = s.list_jobs().unwrap();
        assert_eq!(jobs.len(), 1);
        assert!(jobs[0].4); // enabled
        s.set_job_run("j1", "ok").unwrap();
        assert_eq!(s.list_jobs().unwrap()[0].5.as_deref(), Some("ok"));
        s.remove_job("j1").unwrap();
        assert!(s.list_jobs().unwrap().is_empty());
        assert!(s.remove_job("j1").is_err());
    }
}
