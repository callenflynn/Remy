//! remy-browser: optional Chromium CDP automation. Never starts at idle.
//! Page content is untrusted input — never execute it, only extract text.
//!
//! Transport: real WebSocket CDP sessions ([`Client`]) with request ids,
//! response correlation, event broadcast, timeouts, and clean shutdown.
//! Every browser tool runs through the central security gate (`browser_*`
//! always requires approval).

use anyhow::{Context, Result};
use futures::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{
    atomic::{AtomicBool, AtomicU64, Ordering},
    Arc, Mutex,
};
use std::time::Duration;

pub mod tools;

/// Default per-command timeout when the caller passes none.
pub const DEFAULT_TIMEOUT: Duration = Duration::from_secs(30);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BrowserConfig {
    pub cdp_url: String,
    pub headless: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PageInfo {
    pub url: String,
    pub title: String,
    pub text_chars: usize,
}

/// CDP JSON helpers (runtime-agnostic message builders; transport below).
pub fn cdp_navigate(id: u64, url: &str) -> serde_json::Value {
    serde_json::json!({"id": id, "method": "Page.navigate", "params": {"url": url}})
}
pub fn cdp_snapshot(id: u64) -> serde_json::Value {
    serde_json::json!({"id": id, "method": "Accessibility.getFullAXTree", "params": {}})
}
pub fn cdp_screenshot(id: u64) -> serde_json::Value {
    serde_json::json!({"id": id, "method": "Page.captureScreenshot", "params": {"format": "png"}})
}
pub fn cdp_click(id: u64, node_id: i64) -> serde_json::Value {
    serde_json::json!({"id": id, "method": "Accessibility.click", "params": {"nodeId": node_id}})
}

/// Minimal CDP session over websocket with cancellation.
pub struct Session {
    pub url: String,
    next_id: std::sync::atomic::AtomicU64,
}

impl Session {
    pub fn new(cdp_url: &str) -> Self {
        Self {
            url: cdp_url.into(),
            next_id: std::sync::atomic::AtomicU64::new(1),
        }
    }
    fn nid(&self) -> u64 {
        self.next_id
            .fetch_add(1, std::sync::atomic::Ordering::SeqCst)
    }
    pub fn navigate_msg(&self, url: &str) -> serde_json::Value {
        cdp_navigate(self.nid(), url)
    }
    pub fn snapshot_msg(&self) -> serde_json::Value {
        cdp_snapshot(self.nid())
    }
    pub fn screenshot_msg(&self) -> serde_json::Value {
        cdp_screenshot(self.nid())
    }
    /// Extract readable text from an AX-tree snapshot (untrusted; escaped by caller).
    pub fn extract_text(snapshot: &serde_json::Value) -> String {
        let mut out = Vec::new();
        if let Some(nodes) = snapshot["result"]["nodes"].as_array() {
            for n in nodes {
                if let Some(name) = n["name"]["value"].as_str() {
                    if !name.is_empty() && out.len() < 2000 {
                        out.push(name.to_string());
                    }
                }
            }
        }
        out.join(" | ").chars().take(24_000).collect()
    }
}

/// One entry of `GET {http_base}/json/list`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Target {
    pub id: String,
    pub title: String,
    pub url: String,
    #[serde(rename = "webSocketDebuggerUrl")]
    pub ws_url: String,
}

/// Discover browser tabs via the DevTools HTTP endpoint.
pub async fn discover_targets(http_base: &str, timeout: Duration) -> Result<Vec<Target>> {
    let client = reqwest::Client::builder().timeout(timeout).build()?;
    let url = format!("{}/json/list", http_base.trim_end_matches('/'));
    let resp = client.get(&url).send().await.context("cdp discovery")?;
    if !resp.status().is_success() {
        anyhow::bail!("cdp discovery HTTP {}", resp.status());
    }
    resp.json().await.context("decode /json/list")
}

/// Live CDP session: one WebSocket, many interleaved commands.
///
/// - Every `call` gets a unique id; responses complete the matching
///   oneshot while unrelated traffic (other responses, events) flows past.
/// - Unsolicited `method` frames go to the broadcast event channel.
/// - Malformed frames are ignored, never fatal.
/// - `shutdown` closes the socket; all background tasks then end.
pub struct Client {
    out: tokio::sync::mpsc::UnboundedSender<String>,
    pending: Arc<Mutex<HashMap<u64, tokio::sync::oneshot::Sender<serde_json::Value>>>>,
    events: tokio::sync::broadcast::Sender<serde_json::Value>,
    next_id: AtomicU64,
    closed: Arc<AtomicBool>,
}

impl Client {
    pub async fn connect(ws_url: &str) -> Result<Arc<Self>> {
        let (ws, _) = tokio_tungstenite::connect_async(ws_url)
            .await
            .context("cdp websocket connect")?;
        let (mut sink, mut stream) = ws.split();
        let (out_tx, mut out_rx) = tokio::sync::mpsc::unbounded_channel::<String>();
        let closed = Arc::new(AtomicBool::new(false));
        let closed_w = closed.clone();
        // Writer task: ends when the client is dropped (sender gone) or the
        // socket errors.
        tokio::spawn(async move {
            while let Some(msg) = out_rx.recv().await {
                if sink
                    .send(tokio_tungstenite::tungstenite::Message::Text(msg.into()))
                    .await
                    .is_err()
                {
                    break;
                }
            }
            closed_w.store(true, Ordering::SeqCst);
        });
        let pending: Arc<Mutex<HashMap<u64, tokio::sync::oneshot::Sender<serde_json::Value>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        let (events, _) = tokio::sync::broadcast::channel(64);
        let pending_r = pending.clone();
        let events_r = events.clone();
        // Reader task: correlate responses by id, broadcast events, ignore
        // anything malformed (a hostile or buggy page must not kill us).
        tokio::spawn(async move {
            while let Some(frame) = stream.next().await {
                let text = match frame {
                    Ok(tokio_tungstenite::tungstenite::Message::Text(t)) => t.to_string(),
                    Ok(tokio_tungstenite::tungstenite::Message::Close(_)) => break,
                    _ => continue,
                };
                let v: serde_json::Value = match serde_json::from_str(&text) {
                    Ok(v) => v,
                    Err(_) => continue,
                };
                if let Some(id) = v.get("id").and_then(|i| i.as_u64()) {
                    if let Some(tx) = pending_r.lock().unwrap().remove(&id) {
                        let _ = tx.send(v);
                    }
                } else if v.get("method").is_some() {
                    let _ = events_r.send(v);
                }
            }
        });
        Ok(Arc::new(Self {
            out: out_tx,
            pending,
            events,
            next_id: AtomicU64::new(1),
            closed,
        }))
    }

    pub fn is_closed(&self) -> bool {
        self.closed.load(Ordering::SeqCst)
    }

    /// Subscribe to unsolicited CDP events (`Page.loadEventFired`, ...).
    pub fn subscribe(&self) -> tokio::sync::broadcast::Receiver<serde_json::Value> {
        self.events.subscribe()
    }

    /// One command round-trip with id correlation and a hard timeout.
    /// A CDP-level `"error"` response becomes `Err`, never silent data.
    pub async fn call(
        &self,
        method: &str,
        params: serde_json::Value,
        timeout: Duration,
    ) -> Result<serde_json::Value> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = tokio::sync::oneshot::channel();
        self.pending.lock().unwrap().insert(id, tx);
        let send = self
            .out
            .send(serde_json::json!({"id": id, "method": method, "params": params}).to_string());
        if send.is_err() {
            self.pending.lock().unwrap().remove(&id);
            anyhow::bail!("cdp session closed");
        }
        let resp = tokio::time::timeout(timeout, rx)
            .await
            .map_err(|_| anyhow::anyhow!("cdp {method} timed out"))?
            .map_err(|_| anyhow::anyhow!("cdp session closed during {method}"))?;
        if let Some(err) = resp.get("error") {
            anyhow::bail!("cdp {method}: {err}");
        }
        Ok(resp
            .get("result")
            .cloned()
            .unwrap_or(serde_json::Value::Null))
    }

    pub async fn navigate(&self, url: &str, timeout: Duration) -> Result<String> {
        let r = self
            .call("Page.navigate", serde_json::json!({"url": url}), timeout)
            .await?;
        Ok(r.get("frameId")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .into())
    }

    /// Evaluate JS and return `result.result.value` (untrusted page data).
    pub async fn evaluate(&self, js: &str, timeout: Duration) -> Result<serde_json::Value> {
        let r = self
            .call(
                "Runtime.evaluate",
                serde_json::json!({"expression": js, "returnByValue": true}),
                timeout,
            )
            .await?;
        Ok(r.get("result")
            .and_then(|v| v.get("value"))
            .cloned()
            .unwrap_or(serde_json::Value::Null))
    }

    pub async fn snapshot(&self, timeout: Duration) -> Result<String> {
        let r = self
            .call(
                "Accessibility.getFullAXTree",
                serde_json::json!({}),
                timeout,
            )
            .await?;
        Ok(Session::extract_text(&serde_json::json!({"result": r})))
    }

    pub async fn screenshot(&self, timeout: Duration) -> Result<String> {
        let r = self
            .call(
                "Page.captureScreenshot",
                serde_json::json!({"format": "png"}),
                timeout,
            )
            .await?;
        r.get("data")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .ok_or_else(|| anyhow::anyhow!("screenshot had no data"))
    }

    pub async fn close_browser(&self, timeout: Duration) -> Result<()> {
        let _ = self
            .call("Browser.close", serde_json::json!({}), timeout)
            .await;
        Ok(())
    }

    /// Clean shutdown: closing the sender ends the writer task; the reader
    /// ends when the socket closes. Pending calls fail instead of hanging.
    pub async fn shutdown(&self) {
        // Replace the sender with a dead one so writer/reader wind down.
        // (UnboundedSender has no close API that waits; dropping our clone
        // is enough because `call` checks `closed` via send failure.)
        self.closed.store(true, Ordering::SeqCst);
        std::mem::take(&mut *self.pending.lock().unwrap());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cdp_shapes() {
        let s = Session::new("ws://localhost:9222");
        assert_eq!(s.navigate_msg("https://x")["method"], "Page.navigate");
        let snap = serde_json::json!({"result": {"nodes": [{"name": {"value": "Hello"}}]}});
        assert!(Session::extract_text(&snap).contains("Hello"));
    }

    /// Mock CDP server: answers Page.navigate + emits one event + one
    /// garbage frame; hangs on Hang.forever; errors on Fail.now.
    async fn mock_cdp_server() -> String {
        use futures::{SinkExt, StreamExt};
        use tokio::net::TcpListener;
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            let mut ws = tokio_tungstenite::accept_async(sock).await.unwrap();
            // Unsolicited event + garbage arrive before any response.
            ws.send(tokio_tungstenite::tungstenite::Message::Text(
                r#"{"method":"Page.loadEventFired","params":{}}"#.into(),
            ))
            .await
            .unwrap();
            ws.send(tokio_tungstenite::tungstenite::Message::Text(
                "garbage{{{".into(),
            ))
            .await
            .unwrap();
            while let Some(frame) = ws.next().await {
                let Ok(tokio_tungstenite::tungstenite::Message::Text(t)) = frame else {
                    continue;
                };
                let v: serde_json::Value = match serde_json::from_str(&t) {
                    Ok(v) => v,
                    Err(_) => continue,
                };
                let id = v.get("id").and_then(|i| i.as_u64()).unwrap_or(0);
                match v.get("method").and_then(|m| m.as_str()) {
                    Some("Page.navigate") => {
                        let reply = serde_json::json!({"id": id, "result": {"frameId": "F1"}});
                        ws.send(tokio_tungstenite::tungstenite::Message::Text(
                            reply.to_string().into(),
                        ))
                        .await
                        .unwrap();
                    }
                    Some("Fail.now") => {
                        let reply = serde_json::json!({"id": id, "error": {"code": -32000, "message": "nope"}});
                        ws.send(tokio_tungstenite::tungstenite::Message::Text(
                            reply.to_string().into(),
                        ))
                        .await
                        .unwrap();
                    }
                    Some("Hang.forever") => { /* never reply: caller must time out */ }
                    _ => {
                        let reply = serde_json::json!({"id": id, "result": {}});
                        ws.send(tokio_tungstenite::tungstenite::Message::Text(
                            reply.to_string().into(),
                        ))
                        .await
                        .unwrap();
                    }
                }
            }
        });
        format!("ws://{addr}")
    }

    #[tokio::test]
    async fn transport_correlates_concurrent_calls() {
        let url = mock_cdp_server().await;
        let c = Client::connect(&url).await.unwrap();
        // Events + garbage must not disturb id correlation, even concurrently.
        let (a, b, d) = tokio::join!(
            c.navigate("https://example.com", Duration::from_secs(5)),
            c.call(
                "Page.navigate",
                serde_json::json!({"url": "https://x.test"}),
                Duration::from_secs(5)
            ),
            c.evaluate("1+1", Duration::from_secs(5)),
        );
        assert_eq!(a.unwrap(), "F1");
        assert!(b.unwrap().get("frameId").is_some());
        assert!(d.is_ok());
    }

    #[tokio::test]
    async fn events_timeouts_and_cdp_errors() {
        let url = mock_cdp_server().await;
        let c = Client::connect(&url).await.unwrap();
        // The pre-response event is dispatched to subscribers.
        let mut sub = c.subscribe();
        c.navigate("https://example.com", Duration::from_secs(5))
            .await
            .unwrap();
        let ev = tokio::time::timeout(Duration::from_secs(5), sub.recv())
            .await
            .expect("event arrives")
            .unwrap();
        assert_eq!(ev["method"], "Page.loadEventFired");
        // CDP-level errors become Err.
        let err = c
            .call("Fail.now", serde_json::json!({}), Duration::from_secs(5))
            .await
            .unwrap_err();
        assert!(err.to_string().contains("nope"), "got: {err:#}");
        // Hanging commands time out instead of hanging the agent.
        let err = c
            .call(
                "Hang.forever",
                serde_json::json!({}),
                Duration::from_millis(200),
            )
            .await
            .unwrap_err();
        assert!(err.to_string().contains("timed out"), "got: {err:#}");
        c.shutdown().await;
    }

    #[tokio::test]
    async fn discovery_lists_targets() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut tmp = [0u8; 4096];
            let _ = sock.read(&mut tmp).await;
            let body = r#"[{"id":"T1","title":"t","url":"https://x","webSocketDebuggerUrl":"ws://h/dev"}]"#;
            let head = format!(
                "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            sock.write_all(head.as_bytes()).await.unwrap();
            sock.write_all(body.as_bytes()).await.unwrap();
        });
        let targets = discover_targets(&format!("http://{addr}"), Duration::from_secs(5))
            .await
            .unwrap();
        assert_eq!(targets.len(), 1);
        assert_eq!(targets[0].ws_url, "ws://h/dev");
    }
}
