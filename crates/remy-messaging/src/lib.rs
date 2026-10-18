//! remy-messaging: Discord gateway with approved-user filtering.
//! Sender ID is checked BEFORE content reaches the agent. Unapproved users:
//! no content to agent, no body saved, no attachments, no conversation.
//!
//! [`DiscordRunner`] is the live gateway client (tokio-tungstenite, Gateway
//! API v10): HELLO/IDENTIFY-or-RESUME, heartbeats, reconnect with backoff,
//! duplicate suppression, guild-channel scoping, and clean shutdown owned
//! by the engine. Replies go through [`discord_send`] (REST).

use anyhow::{Context, Result};
use futures::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::sync::{
    atomic::{AtomicBool, AtomicI64, Ordering},
    Arc, Mutex,
};
use std::time::Duration;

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

/// Where an approved sender's message may come from. DMs are always
/// allowed; guild messages only in explicitly allowed channels (empty =
/// none). Replies and mentions never change the sender, so they grant
/// nothing by themselves.
#[derive(Debug, Clone, Default)]
pub struct ChannelScope {
    pub guild_channel_ids: Vec<String>,
}

impl ChannelScope {
    pub fn allows(&self, msg: &InboundMessage, guild_id: Option<&str>) -> bool {
        if guild_id.is_none() {
            return true; // DM
        }
        self.guild_channel_ids.iter().any(|c| c == &msg.channel_id)
    }
}

/// Approved-message handler: runs the agent and optionally returns a reply.
/// Unapproved content never reaches this trait.
#[async_trait::async_trait]
pub trait AgentSink: Send + Sync {
    async fn ingest(&self, msg: InboundMessage) -> Option<String>;
}

/// Intent bits: guilds + guild messages + DMs + content.
pub const INTENT_BITS: u64 = 1 | 512 | 4096 | 32768;

/// Live Discord gateway client, owned by the engine like every other
/// module. `gateway_url` defaults to Discord's; tests point it at a mock.
pub struct DiscordRunner {
    pub gateway_url: String,
    /// REST base (official API in production; local mock in tests).
    pub rest_base: String,
    pub scope: ChannelScope,
    /// Reply sent to unapproved senders WITHOUT processing their message.
    /// None = silent drop.
    pub unapproved_reply: Option<String>,
    gateway: Arc<Gateway>,
    sink: Arc<dyn AgentSink>,
    stop: Arc<AtomicBool>,
}

impl DiscordRunner {
    pub fn new(
        gateway: Arc<Gateway>,
        sink: Arc<dyn AgentSink>,
        scope: ChannelScope,
        unapproved_reply: Option<String>,
    ) -> Self {
        Self {
            gateway_url: "wss://gateway.discord.gg/?v=10&encoding=json".into(),
            rest_base: "https://discord.com/api/v10".into(),
            gateway,
            sink,
            scope,
            unapproved_reply,
            stop: Arc::new(AtomicBool::new(false)),
        }
    }

    pub fn stop(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }

    /// Connect + serve until `stop()`; reconnects with bounded backoff and
    /// attempts RESUME before falling back to a fresh IDENTIFY.
    pub async fn run_forever(&self, token: &str) -> Result<()> {
        let mut backoff = Duration::from_secs(1);
        let mut session_id: Option<String> = None;
        let seq = Arc::new(AtomicI64::new(-1));
        while !self.stop.load(Ordering::SeqCst) {
            match self.serve_once(token, &mut session_id, &seq).await {
                Ok(()) => break, // clean shutdown requested
                Err(e) => {
                    tracing::warn!("discord gateway error: {e:#}; reconnecting");
                    session_id = None; // resume state may be stale; re-identify
                    tokio::time::sleep(backoff).await;
                    backoff = (backoff * 2).min(Duration::from_secs(60));
                }
            }
        }
        Ok(())
    }

    async fn serve_once(
        &self,
        token: &str,
        session_id: &mut Option<String>,
        seq: &Arc<AtomicI64>,
    ) -> Result<()> {
        let (ws, _) = tokio_tungstenite::connect_async(&self.gateway_url)
            .await
            .context("discord gateway connect")?;
        let (mut sink, mut stream) = ws.split();
        let (out_tx, mut out_rx) = tokio::sync::mpsc::unbounded_channel::<String>();
        // Writer task.
        let writer = tokio::spawn(async move {
            while let Some(msg) = out_rx.recv().await {
                if sink
                    .send(tokio_tungstenite::tungstenite::Message::Text(msg.into()))
                    .await
                    .is_err()
                {
                    break;
                }
            }
        });
        let send = |v: serde_json::Value| {
            let _ = out_tx.send(v.to_string());
        };
        // Expect HELLO first (bounded wait — a silent peer must not hang us).
        let hello: serde_json::Value = tokio::time::timeout(Duration::from_secs(15), async {
            while let Some(frame) = stream.next().await {
                if let Ok(tokio_tungstenite::tungstenite::Message::Text(t)) = frame {
                    if let Ok(v) = serde_json::from_str::<serde_json::Value>(&t) {
                        return Ok::<_, anyhow::Error>(v);
                    }
                }
            }
            anyhow::bail!("gateway closed before hello")
        })
        .await
        .map_err(|_| anyhow::anyhow!("discord hello timed out"))??;
        if hello.get("op").and_then(|o| o.as_u64()) != Some(10) {
            anyhow::bail!("expected hello, got {hello}");
        }
        let interval_ms = hello["d"]["heartbeat_interval"].as_u64().unwrap_or(41250);
        // IDENTIFY or RESUME.
        if let Some(sid) = session_id.clone() {
            send(
                serde_json::json!({"op": 6, "d": {"token": token, "session_id": sid, "seq": seq.load(Ordering::SeqCst)}}),
            );
        } else {
            send(serde_json::json!({"op": 2, "d": {
                "token": token,
                "intents": INTENT_BITS,
                "properties": {"os": "linux", "browser": "remy", "device": "remy"},
            }}));
        }
        // Heartbeat task.
        let hb_send = {
            let out = out_tx_clone(&out_tx);
            let seq = seq.clone();
            let stop = self.stop.clone();
            tokio::spawn(async move {
                loop {
                    // Floor of 50ms: a zero interval from a hostile peer
                    // must not become a busy loop.
                    tokio::time::sleep(Duration::from_millis(interval_ms.max(50))).await;
                    if stop.load(Ordering::SeqCst) {
                        break;
                    }
                    let s = seq.load(Ordering::SeqCst);
                    let d = if s < 0 {
                        serde_json::Value::Null
                    } else {
                        serde_json::json!(s)
                    };
                    if out
                        .send(serde_json::json!({"op": 1, "d": d}).to_string())
                        .is_err()
                    {
                        break;
                    }
                }
            })
        };
        let mut self_id: Option<String> = None;
        // Dispatch loop.
        while let Some(frame) = stream.next().await {
            if self.stop.load(Ordering::SeqCst) {
                break;
            }
            let Ok(tokio_tungstenite::tungstenite::Message::Text(t)) = frame else {
                continue;
            };
            let Ok(v) = serde_json::from_str::<serde_json::Value>(&t) else {
                continue;
            };
            match v.get("op").and_then(|o| o.as_u64()) {
                Some(0) => {
                    if let Some(s) = v.get("s").and_then(|s| s.as_i64()) {
                        seq.store(s, Ordering::SeqCst);
                    }
                    match v.get("t").and_then(|t| t.as_str()) {
                        Some("READY") => {
                            *session_id = v["d"]["session_id"].as_str().map(|s| s.into());
                            self_id = v["d"]["user"]["id"].as_str().map(|s| s.into());
                        }
                        Some("RESUMED") => {}
                        Some("MESSAGE_CREATE") => {
                            self.on_message_create(&v["d"], self_id.as_deref(), token)
                                .await;
                        }
                        _ => {}
                    }
                }
                Some(7) => {
                    // Server asks for reconnect: break to re-enter (resume).
                    break;
                }
                Some(9) => {
                    // Invalid session: fresh identify next round.
                    *session_id = None;
                    if v.get("d").and_then(|d| d.as_bool()) != Some(true) {
                        tokio::time::sleep(Duration::from_secs(2)).await;
                    }
                    break;
                }
                Some(11) => {} // heartbeat ACK
                _ => {}
            }
        }
        hb_send.abort();
        writer.abort();
        if self.stop.load(Ordering::SeqCst) {
            Ok(())
        } else {
            anyhow::bail!("gateway stream ended")
        }
    }

    async fn on_message_create(&self, d: &serde_json::Value, self_id: Option<&str>, token: &str) {
        let author = d["author"]["id"].as_str().unwrap_or("");
        if author.is_empty() {
            return;
        }
        if Some(author) == self_id || d["author"]["bot"].as_bool().unwrap_or(false) {
            return; // never process our own or other bots' messages
        }
        let event_id = d["id"].as_str().unwrap_or("");
        if !event_id.is_empty() && self.gateway.check_duplicate(event_id) {
            return; // reconnect redelivery
        }
        let attachments = d["attachments"].as_array().map(|a| a.len()).unwrap_or(0);
        let msg = InboundMessage {
            platform: "discord".into(),
            sender_id: author.into(),
            channel_id: d["channel_id"].as_str().unwrap_or("").into(),
            body: d["content"].as_str().unwrap_or("").into(),
            has_attachments: attachments > 0,
        };
        // Allowlist FIRST: unapproved content goes nowhere near the agent.
        if !self.gateway.authorize(&msg).allowed {
            if let Some(reply) = self.unapproved_reply.clone() {
                let _ = discord_send_to(&self.rest_base, token, &msg.channel_id, &reply).await;
            }
            return;
        }
        let guild = d["guild_id"].as_str();
        if !self.scope.allows(&msg, guild) {
            return; // approved user, out-of-scope channel: silent drop
        }
        if self.gateway.handle_approved(&msg).is_err() {
            return;
        }
        let channel = d["channel_id"].as_str().unwrap_or("").to_string();
        if let Some(reply) = self.sink.ingest(msg).await {
            // Replies are best-effort; a failed send must not re-ingest.
            let short: String = reply.chars().take(1900).collect();
            let _ = discord_send_to(&self.rest_base, token, &channel, &short).await;
        }
    }
}

fn out_tx_clone(
    tx: &tokio::sync::mpsc::UnboundedSender<String>,
) -> tokio::sync::mpsc::UnboundedSender<String> {
    tx.clone()
}

/// Discord REST helper against an explicit base URL. Errors carry the HTTP
/// status and a truncated body — never the token.
pub async fn discord_send_to(
    base: &str,
    bot_token: &str,
    channel_id: &str,
    content: &str,
) -> Result<String> {
    let client = reqwest::Client::new();
    let resp = client
        .post(format!(
            "{}/channels/{channel_id}/messages",
            base.trim_end_matches('/')
        ))
        .header("Authorization", format!("Bot {bot_token}"))
        .json(&serde_json::json!({"content": content}))
        .send()
        .await?;
    let status = resp.status();
    if !status.is_success() {
        let body: String = resp
            .text()
            .await
            .unwrap_or_default()
            .chars()
            .take(300)
            .collect();
        anyhow::bail!("discord send {status}: {body}");
    }
    Ok("sent".into())
}

/// Discord REST helper: send a message via bot token (token from env/store).
pub async fn discord_send(bot_token: &str, channel_id: &str, content: &str) -> Result<String> {
    discord_send_to(
        "https://discord.com/api/v10",
        bot_token,
        channel_id,
        content,
    )
    .await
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

    struct ScriptSink {
        seen: Mutex<Vec<String>>,
    }
    #[async_trait::async_trait]
    impl AgentSink for ScriptSink {
        async fn ingest(&self, msg: InboundMessage) -> Option<String> {
            self.seen.lock().unwrap().push(msg.body.clone());
            Some(format!("reply:{}", msg.body))
        }
    }

    /// Mock Discord REST: records (channel, content), answers 200 or the
    /// configured failure status.
    async fn mock_rest(status: u16) -> (String, Arc<Mutex<Vec<(String, String)>>>) {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let hits: Arc<Mutex<Vec<(String, String)>>> = Arc::new(Mutex::new(vec![]));
        let hits_srv = hits.clone();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            loop {
                let (mut sock, _) = match listener.accept().await {
                    Ok(s) => s,
                    Err(_) => break,
                };
                let mut buf = vec![0u8; 16384];
                let n = sock.read(&mut buf).await.unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]).to_string();
                // Path: POST /channels/<id>/messages ; body JSON after blank line.
                let channel = req
                    .lines()
                    .next()
                    .unwrap_or("")
                    .split_whitespace()
                    .nth(1)
                    .unwrap_or("")
                    .replace("/channels/", "")
                    .replace("/messages", "");
                let content = req
                    .split("\r\n\r\n")
                    .nth(1)
                    .and_then(|b| serde_json::from_str::<serde_json::Value>(b).ok())
                    .and_then(|v| v["content"].as_str().map(|s| s.to_string()))
                    .unwrap_or_default();
                hits_srv.lock().unwrap().push((channel, content));
                let body = if status == 200 {
                    r#"{"id":"m1"}"#
                } else {
                    "nope"
                };
                let reason = if status == 200 { "OK" } else { "Unauthorized" };
                let head = format!(
                    "HTTP/1.1 {status} {reason}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                    body.len()
                );
                if sock.write_all(head.as_bytes()).await.is_err() {
                    break;
                }
                if sock.write_all(body.as_bytes()).await.is_err() {
                    break;
                }
            }
        });
        (format!("http://{addr}"), hits)
    }

    fn message_event(
        id: &str,
        author: &str,
        channel: &str,
        content: &str,
        extra: serde_json::Value,
    ) -> String {
        let mut d = serde_json::json!({
            "id": id,
            "author": {"id": author, "bot": false},
            "channel_id": channel,
            "content": content,
            "attachments": [],
        });
        if let serde_json::Value::Object(m) = extra {
            if let serde_json::Value::Object(dm) = &mut d {
                dm.extend(m);
            }
        }
        serde_json::json!({"op": 0, "s": 5, "t": "MESSAGE_CREATE", "d": d}).to_string()
    }

    /// Full gateway round-trip against mocks: identify, allowlist, dedup,
    /// guild scope, self/bot ignore, heartbeats, replies. No real Discord.
    #[tokio::test]
    async fn gateway_end_to_end_against_mocks() {
        use futures::{SinkExt, StreamExt};
        let (rest_url, hits) = mock_rest(200).await;
        let seen_ident: Arc<Mutex<Vec<serde_json::Value>>> = Arc::new(Mutex::new(vec![]));
        let seen_hb: Arc<Mutex<usize>> = Arc::new(Mutex::new(0));
        let ident_r = seen_ident.clone();
        let hb_r = seen_hb.clone();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            let mut ws = tokio_tungstenite::accept_async(sock).await.unwrap();
            use tokio_tungstenite::tungstenite::Message as M;
            ws.send(M::Text(
                r#"{"op":10,"d":{"heartbeat_interval":100}}"#.into(),
            ))
            .await
            .unwrap();
            // First client frame must be IDENTIFY with intents + token.
            if let Some(Ok(M::Text(t))) = ws.next().await {
                let v: serde_json::Value = serde_json::from_str(&t).unwrap();
                assert_eq!(v["op"], 2);
                ident_r.lock().unwrap().push(v);
            }
            ws.send(M::Text(
                r#"{"op":0,"s":1,"t":"READY","d":{"session_id":"S1","user":{"id":"bot1"}}}"#.into(),
            ))
            .await
            .unwrap();
            // Approved DM, its redelivery, stranger, self, out-of-scope guild.
            for ev in [
                message_event("ev1", "owner1", "ch1", "hello owner", serde_json::json!({})),
                message_event("ev1", "owner1", "ch1", "hello owner", serde_json::json!({})),
                message_event("ev2", "stranger", "ch2", "let me in", serde_json::json!({})),
                message_event(
                    "ev3",
                    "bot1",
                    "ch1",
                    "my own message",
                    serde_json::json!({"author": {"id": "bot1", "bot": true}}),
                ),
                message_event(
                    "ev4",
                    "owner1",
                    "ch9",
                    "guild hello",
                    serde_json::json!({"guild_id": "g1"}),
                ),
            ] {
                ws.send(M::Text(ev.into())).await.unwrap();
            }
            // Collect heartbeats briefly, then close (client must reconnect).
            let deadline = tokio::time::Instant::now() + Duration::from_millis(600);
            while tokio::time::Instant::now() < deadline {
                match tokio::time::timeout(Duration::from_millis(150), ws.next()).await {
                    Ok(Some(Ok(M::Text(t)))) => {
                        if t.contains("\"op\":1") {
                            *hb_r.lock().unwrap() += 1;
                        }
                    }
                    _ => break,
                }
            }
        });
        let gateway = Gateway::new(vec!["owner1".into()]);
        let sink = Arc::new(ScriptSink {
            seen: Mutex::new(vec![]),
        });
        let mut runner = DiscordRunner::new(
            gateway,
            sink.clone(),
            ChannelScope {
                guild_channel_ids: vec![],
            },
            Some("not approved".into()),
        );
        runner.gateway_url = format!("ws://{addr}");
        runner.rest_base = rest_url;
        let run = tokio::spawn(async move {
            let _ = runner.run_forever("TESTTOKEN").await;
        });
        // Wait for the approved message to be ingested (bounded).
        for _ in 0..100 {
            if !sink.seen.lock().unwrap().is_empty() {
                break;
            }
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        // Let replies + heartbeats land, then stop cleanly.
        tokio::time::sleep(Duration::from_millis(700)).await;
        run.abort();
        // IDENTIFY carried the token + message-content intents.
        let ident = seen_ident.lock().unwrap();
        assert_eq!(ident.len(), 1);
        assert_eq!(ident[0]["d"]["token"], "TESTTOKEN");
        assert!(ident[0]["d"]["intents"].as_u64().unwrap() & 32768 != 0);
        // Exactly one ingestion: dedup killed the redelivery; stranger,
        // self, and out-of-scope guild granted nothing.
        assert_eq!(*sink.seen.lock().unwrap(), vec!["hello owner".to_string()]);
        // Heartbeats flowed (connection stays alive).
        assert!(*seen_hb.lock().unwrap() > 0);
        // REST: agent reply to ch1 + unapproved notice to ch2, nothing else.
        let hits = hits.lock().unwrap();
        assert!(
            hits.iter()
                .any(|(c, b)| c == "ch1" && b.contains("reply:hello owner")),
            "got: {hits:?}"
        );
        assert!(
            hits.iter()
                .any(|(c, b)| c == "ch2" && b.contains("not approved")),
            "got: {hits:?}"
        );
        assert!(
            !hits.iter().any(|(c, _)| c == "ch9"),
            "guild leak: {hits:?}"
        );
    }

    #[tokio::test]
    async fn rest_errors_never_carry_the_token() {
        let (url, _) = mock_rest(401).await;
        let err = discord_send_to(&url, "SUPERSECRET", "ch", "hi")
            .await
            .unwrap_err();
        let msg = format!("{err:#}");
        assert!(msg.contains("401"));
        assert!(!msg.contains("SUPERSECRET"), "token leak: {msg}");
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
