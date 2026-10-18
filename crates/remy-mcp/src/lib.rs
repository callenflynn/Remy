//! remy-mcp: MCP clients (local stdio + remote HTTP). Discovery, filtering,
//! timeouts. MCP tools execute through the same security gate.
//!
//! Transports: newline-delimited JSON-RPC over a supervised child process
//! ([`StdioClient`]: initialize handshake, tools/list, tools/call with id
//! correlation, timeouts, cancellation, cleanup) and HTTP JSON-RPC
//! ([`HttpClient`]). Discovered tools register into the agent [`Registry`]
//! as `mcp_<server>_<tool>` with `needs_approval = true`; the classifier
//! additionally gates every `mcp_*` name, so a compromised server cannot
//! sneak a sensitive tool past the central engine.

use anyhow::{Context, Result};
use remy_tools::{Registry, Tool, ToolCtx, ToolDef};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub use remy_tools::Registry as ToolRegistry;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpServerConfig {
    pub name: String,
    pub transport: String, // "stdio" | "http"
    pub command: Vec<String>,
    pub url: String,
    #[serde(default)]
    pub include: Vec<String>,
    #[serde(default)]
    pub exclude: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct McpTool {
    pub name: String,
    pub description: String,
    pub schema: serde_json::Value,
}

pub fn filter_tools(tools: &[McpTool], include: &[String], exclude: &[String]) -> Vec<McpTool> {
    tools
        .iter()
        .filter(|t| {
            if !include.is_empty() && !include.iter().any(|p| t.name.contains(p)) {
                return false;
            }
            if exclude.iter().any(|p| t.name.contains(p)) {
                return false;
            }
            true
        })
        .cloned()
        .collect()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct JsonRpcReq {
    pub jsonrpc: String,
    pub id: u64,
    pub method: String,
    pub params: serde_json::Value,
}

/// List tools over HTTP transport with timeout.
pub async fn list_tools_http(url: &str, timeout_secs: u64) -> Result<Vec<McpTool>> {
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(timeout_secs))
        .build()?;
    let req = JsonRpcReq {
        jsonrpc: "2.0".into(),
        id: 1,
        method: "tools/list".into(),
        params: serde_json::json!({}),
    };
    let resp = client.post(url).json(&req).send().await?;
    if !resp.status().is_success() {
        anyhow::bail!(
            "mcp {}: {}",
            resp.status(),
            resp.text().await.unwrap_or_default()
        );
    }
    let v: serde_json::Value = resp.json().await?;
    let tools = v["result"]["tools"]
        .as_array()
        .cloned()
        .unwrap_or_default()
        .iter()
        .map(|t| McpTool {
            name: t["name"].as_str().unwrap_or("").into(),
            description: t["description"].as_str().unwrap_or("").into(),
            schema: t["inputSchema"].clone(),
        })
        .collect();
    Ok(tools)
}

/// Call a tool over HTTP transport with timeout.
pub async fn call_tool_http(
    url: &str,
    name: &str,
    args: &serde_json::Value,
    timeout_secs: u64,
) -> Result<String> {
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(timeout_secs))
        .build()?;
    let req = JsonRpcReq {
        jsonrpc: "2.0".into(),
        id: 2,
        method: "tools/call".into(),
        params: serde_json::json!({"name": name, "arguments": args}),
    };
    let resp = client.post(url).json(&req).send().await?;
    let v: serde_json::Value = resp.json().await?;
    Ok(v["result"].to_string())
}

/// Spawn a local stdio MCP server (supervised child). Returns child for the supervisor.
pub async fn spawn_stdio(cmd: &[String]) -> Result<tokio::process::Child> {
    if cmd.is_empty() {
        anyhow::bail!("empty command");
    }
    let mut c = tokio::process::Command::new(&cmd[0]);
    if cmd.len() > 1 {
        c.args(&cmd[1..]);
    }
    c.stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    Ok(c.spawn()?)
}

/// Negotiated protocol version we speak. Servers answering with an older
/// version still work; the negotiated value is recorded, not assumed.
pub const PROTOCOL_VERSION: &str = "2024-11-05";

/// Live stdio MCP session: one child process, interleaved JSON-RPC.
/// Reader/writer background tasks end when the client is closed or the
/// child exits; pending calls fail instead of hanging.
#[derive(Debug)]
pub struct StdioClient {
    inbox: tokio::sync::mpsc::UnboundedSender<String>,
    pending: Arc<Mutex<HashMap<u64, tokio::sync::oneshot::Sender<serde_json::Value>>>>,
    next_id: std::sync::atomic::AtomicU64,
    child: Mutex<Option<tokio::process::Child>>,
    pub server_name: String,
    pub negotiated_version: Mutex<String>,
}

impl StdioClient {
    /// Spawn the server and run initialize + notifications/initialized.
    pub async fn start(cmd: &[String], server_name: &str) -> Result<Arc<Self>> {
        let mut child = spawn_stdio(cmd).await?;
        let stdin = child.stdin.take().context("server stdin")?;
        let stdout = child.stdout.take().context("server stdout")?;
        let (inbox, mut in_rx) = tokio::sync::mpsc::unbounded_channel::<String>();
        let pending: Arc<Mutex<HashMap<u64, tokio::sync::oneshot::Sender<serde_json::Value>>>> =
            Arc::new(Mutex::new(HashMap::new()));
        // Writer: lines to the child.
        tokio::spawn(async move {
            use tokio::io::AsyncWriteExt;
            let mut stdin = stdin;
            while let Some(line) = in_rx.recv().await {
                if stdin.write_all(line.as_bytes()).await.is_err() {
                    break;
                }
                if stdin.write_all(b"\n").await.is_err() {
                    break;
                }
            }
        });
        // Reader: correlate responses by id; drop notifications and garbage.
        let pending_r = pending.clone();
        tokio::spawn(async move {
            use tokio::io::{AsyncBufReadExt, BufReader};
            let mut lines = BufReader::new(stdout).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                if line.trim().is_empty() {
                    continue;
                }
                let v: serde_json::Value = match serde_json::from_str(&line) {
                    Ok(v) => v,
                    Err(_) => continue, // malformed server output never kills us
                };
                if let Some(id) = v.get("id").and_then(|i| i.as_u64()) {
                    if let Some(tx) = pending_r.lock().unwrap().remove(&id) {
                        let _ = tx.send(v);
                    }
                }
            }
            // EOF (child died): fail everything still waiting.
            pending_r.lock().unwrap().clear();
        });
        let client = Arc::new(Self {
            inbox,
            pending,
            next_id: std::sync::atomic::AtomicU64::new(1),
            child: Mutex::new(Some(child)),
            server_name: server_name.into(),
            negotiated_version: Mutex::new(String::new()),
        });
        client.initialize().await?;
        Ok(client)
    }

    fn next(&self) -> u64 {
        self.next_id
            .fetch_add(1, std::sync::atomic::Ordering::SeqCst)
    }

    async fn request(
        &self,
        method: &str,
        params: serde_json::Value,
        timeout: Duration,
        cancel: &tokio::sync::watch::Receiver<bool>,
    ) -> Result<serde_json::Value> {
        let id = self.next();
        let (tx, rx) = tokio::sync::oneshot::channel();
        self.pending.lock().unwrap().insert(id, tx);
        let line = serde_json::json!({
            "jsonrpc": "2.0", "id": id, "method": method, "params": params
        })
        .to_string();
        if self.inbox.send(line).is_err() {
            self.pending.lock().unwrap().remove(&id);
            anyhow::bail!("mcp {}: server gone", self.server_name);
        }
        let mut cancel = cancel.clone();
        // A dropped sender means "no canceller", never "cancel now": only
        // an explicit `true` value cancels. (Watch senders owned by short
        // scopes must not abort in-flight calls when they drop.)
        let cancelled = async {
            loop {
                match cancel.changed().await {
                    Ok(()) => {
                        if *cancel.borrow() {
                            break;
                        }
                    }
                    Err(_) => std::future::pending::<()>().await,
                }
            }
        };
        let resp = tokio::select! {
            r = tokio::time::timeout(timeout, rx) => r
                .map_err(|_| anyhow::anyhow!("mcp {} {method} timed out", self.server_name))?
                .map_err(|_| anyhow::anyhow!("mcp {}: connection closed during {method}", self.server_name))?,
            _ = cancelled => {
                self.pending.lock().unwrap().remove(&id);
                anyhow::bail!("mcp {method} cancelled")
            }
        };
        if let Some(err) = resp.get("error") {
            anyhow::bail!("mcp {method}: {err}");
        }
        Ok(resp
            .get("result")
            .cloned()
            .unwrap_or(serde_json::Value::Null))
    }

    fn notify(&self, method: &str) {
        let line = serde_json::json!({"jsonrpc": "2.0", "method": method}).to_string();
        let _ = self.inbox.send(line);
    }

    async fn initialize(&self) -> Result<()> {
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let r = self
            .request(
                "initialize",
                serde_json::json!({
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "clientInfo": {"name": "remy", "version": env!("CARGO_PKG_VERSION")},
                }),
                Duration::from_secs(15),
                &rx,
            )
            .await?;
        *self.negotiated_version.lock().unwrap() = r
            .get("protocolVersion")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string();
        self.notify("notifications/initialized");
        Ok(())
    }

    pub async fn list_tools(
        &self,
        timeout: Duration,
        cancel: &tokio::sync::watch::Receiver<bool>,
    ) -> Result<Vec<McpTool>> {
        let r = self
            .request("tools/list", serde_json::json!({}), timeout, cancel)
            .await?;
        Ok(r["tools"]
            .as_array()
            .cloned()
            .unwrap_or_default()
            .iter()
            .map(|t| McpTool {
                name: t["name"].as_str().unwrap_or("").into(),
                description: t["description"].as_str().unwrap_or("").into(),
                schema: t["inputSchema"].clone(),
            })
            .collect())
    }

    /// Invoke a tool. Structured content blocks are flattened to text;
    /// `isError` results become `Err` so failures never masquerade as data.
    pub async fn call_tool(
        &self,
        name: &str,
        args: &serde_json::Value,
        timeout: Duration,
        cancel: &tokio::sync::watch::Receiver<bool>,
    ) -> Result<String> {
        let r = self
            .request(
                "tools/call",
                serde_json::json!({"name": name, "arguments": args}),
                timeout,
                cancel,
            )
            .await?;
        if r.get("isError").and_then(|v| v.as_bool()).unwrap_or(false) {
            anyhow::bail!("mcp tool {name} reported error: {}", r["content"]);
        }
        let mut out = String::new();
        if let Some(blocks) = r.get("content").and_then(|c| c.as_array()) {
            for b in blocks {
                match b.get("type").and_then(|t| t.as_str()) {
                    Some("text") => {
                        out.push_str(b.get("text").and_then(|t| t.as_str()).unwrap_or(""))
                    }
                    other => out.push_str(&format!("\n[{other:?} content omitted]\n")),
                }
            }
        } else {
            out = r.to_string();
        }
        Ok(out)
    }

    /// Kill the child and fail pending calls. Supervised: no orphan.
    /// The child handle is taken out of the lock BEFORE awaiting, so a
    /// stuck child cannot wedge other lock users.
    pub async fn close(&self) {
        let child = self.child.lock().unwrap().take();
        if let Some(mut child) = child {
            let _ = child.start_kill();
            let _ = child.wait().await;
        }
        self.pending.lock().unwrap().clear();
    }

    pub fn child_pid(&self) -> Option<u32> {
        self.child.lock().unwrap().as_ref().and_then(|c| c.id())
    }
}

/// One discovered MCP tool, executable through the agent registry.
/// The registry name is namespaced (`mcp_<server>_<tool>`) so a hostile
/// server cannot shadow built-ins like `run_command` or `file_delete`.
/// `needs_approval` is always true: even Safe-looking MCP tools need the
/// central gate (the classifier also forces `mcp_*` to NeedsApproval).
struct McpToolHandle {
    client: Arc<StdioClient>,
    qualified: String,
    inner: McpTool,
}

#[async_trait::async_trait]
impl Tool for McpToolHandle {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: self.qualified.clone(),
            description: format!(
                "MCP {}: {}",
                self.client.server_name, self.inner.description
            ),
            parameters: if self.inner.schema.is_null() {
                serde_json::json!({"type":"object"})
            } else {
                self.inner.schema.clone()
            },
            needs_approval: true,
            timeout_secs: 120,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        // Argument shape is validated against the tool's own schema when it
        // declares required fields; malformed calls fail before the server.
        if let Some(req) = self.inner.schema.get("required").and_then(|v| v.as_array()) {
            for key in req.iter().filter_map(|v| v.as_str()) {
                if args.get(key).is_none() {
                    anyhow::bail!("mcp {}: missing required argument {key}", self.qualified);
                }
            }
        }
        self.client
            .call_tool(
                &self.inner.name,
                &args,
                Duration::from_secs(120),
                &ctx.cancel,
            )
            .await
    }
}

/// Discover tools on a connected server, apply include/exclude filtering,
/// and register namespaced handles into the agent registry.
pub async fn register_stdio_tools(
    registry: &mut Registry,
    client: &Arc<StdioClient>,
    include: &[String],
    exclude: &[String],
    timeout: Duration,
    cancel: &tokio::sync::watch::Receiver<bool>,
) -> Result<Vec<String>> {
    let tools = client.list_tools(timeout, cancel).await?;
    let kept = filter_tools(&tools, include, exclude);
    let mut names = Vec::new();
    for t in kept {
        let qualified = format!("mcp_{}_{}", client.server_name, t.name);
        names.push(qualified.clone());
        registry.register(Arc::new(McpToolHandle {
            client: client.clone(),
            qualified,
            inner: t,
        }));
    }
    Ok(names)
}

#[cfg(test)]
mod tests {
    use super::*;
    /// Fake MCP server (real child process, real stdio framing): speaks
    /// initialize, tools/list, tools/call; emits a garbage line first to
    /// prove the reader tolerates malformed output.
    const FAKE_SERVER: &str = r#"
import sys, json
sys.stdout.write("this is not json\n")
sys.stdout.flush()
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        req = json.loads(line)
    except Exception:
        continue
    rid, m, p = req.get("id"), req.get("method"), req.get("params", {})
    if m == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "0"}}
    elif m == "tools/list":
        res = {"tools": [{"name": "echo", "description": "echo back", "inputSchema": {"type": "object", "required": ["text"]}}, {"name": "boom", "description": "fails", "inputSchema": {"type": "object"}}]}
    elif m == "tools/call":
        if p.get("name") == "boom":
            res = {"content": [{"type": "text", "text": "kaput"}], "isError": True}
        elif p.get("name") == "hang":
            continue
        else:
            res = {"content": [{"type": "text", "text": "echo:" + json.dumps(p.get("arguments", {}))}]}
    else:
        res = None
    if res is None:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "unknown"}}) + "\n")
    else:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": res}) + "\n")
    sys.stdout.flush()
"#;

    fn fake_cmd() -> Vec<String> {
        let dir = std::env::temp_dir();
        let path = dir.join("remy-fake-mcp.py");
        std::fs::write(&path, FAKE_SERVER).unwrap();
        vec!["python3".to_string(), path.to_string_lossy().to_string()]
    }

    fn test_cancel() -> tokio::sync::watch::Receiver<bool> {
        tokio::sync::watch::channel(false).1
    }

    #[tokio::test]
    async fn stdio_end_to_end_against_fake_server() {
        let cmd = fake_cmd();
        let client = StdioClient::start(&cmd, "fake").await.unwrap();
        assert_eq!(&*client.negotiated_version.lock().unwrap(), "2024-11-05");
        let cancel = test_cancel();
        let tools = client
            .list_tools(Duration::from_secs(5), &cancel)
            .await
            .unwrap();
        assert_eq!(tools.len(), 2);
        // Successful structured call flattens content blocks to text.
        let out = client
            .call_tool(
                "echo",
                &serde_json::json!({"text": "hi"}),
                Duration::from_secs(5),
                &cancel,
            )
            .await
            .unwrap();
        assert!(out.contains("echo:") && out.contains("hi"), "got: {out}");
        // isError results are errors, never data.
        assert!(client
            .call_tool(
                "boom",
                &serde_json::json!({}),
                Duration::from_secs(5),
                &cancel
            )
            .await
            .is_err());
        // Unknown methods surface protocol errors.
        assert!(client
            .request(
                "nope.unknown",
                serde_json::json!({}),
                Duration::from_secs(5),
                &cancel
            )
            .await
            .is_err());
        // Hanging calls time out instead of hanging the agent.
        let err = client
            .call_tool(
                "hang",
                &serde_json::json!({}),
                Duration::from_millis(300),
                &cancel,
            )
            .await
            .unwrap_err();
        assert!(err.to_string().contains("timed out"), "got: {err:#}");
        // Registration namespaces tools and approval-gates them.
        let mut registry = Registry::new();
        let names = register_stdio_tools(
            &mut registry,
            &client,
            &[],
            &["boom".to_string()],
            Duration::from_secs(5),
            &cancel,
        )
        .await
        .unwrap();
        assert_eq!(names, vec!["mcp_fake_echo".to_string()]);
        // Unapproved MCP tool use is refused BEFORE the server runs it.
        let q = remy_security::ApprovalQueue::new(Duration::from_secs(60));
        let (_tx, rx) = tokio::sync::watch::channel(false);
        let ctx = ToolCtx {
            workdir: ".".into(),
            cancel: rx,
        };
        let err = registry
            .exec_gated(
                &q,
                "mcp_fake_echo",
                serde_json::json!({"text": "hi"}),
                &ctx,
                None,
            )
            .await
            .unwrap_err();
        assert!(err.to_string().contains("needs approval"), "got: {err:#}");
        // Approved exact args execute through the real server.
        let args = serde_json::json!({"text": "approved"});
        let id = q.request("mcp_fake_echo", &args);
        q.approve(&id, "mcp_fake_echo", &args).unwrap();
        let out = registry
            .exec_gated(&q, "mcp_fake_echo", args, &ctx, Some(&id))
            .await
            .unwrap();
        assert!(out.contains("approved"), "got: {out}");
        // Missing required schema args fail before touching the server.
        let id2 = q.request("mcp_fake_echo", &serde_json::json!({}));
        q.approve(&id2, "mcp_fake_echo", &serde_json::json!({}))
            .unwrap();
        assert!(registry
            .exec_gated(&q, "mcp_fake_echo", serde_json::json!({}), &ctx, Some(&id2))
            .await
            .is_err());
        // Cleanup kills the child: no orphan.
        let pid = client.child_pid().expect("child pid");
        client.close().await;
        assert!(client.child_pid().is_none());
        #[cfg(unix)]
        {
            tokio::time::sleep(Duration::from_millis(200)).await;
            let alive = unsafe {
                extern "C" {
                    fn kill(pid: i32, sig: i32) -> i32;
                }
                kill(pid as i32, 0) == 0
            };
            assert!(!alive, "mcp child {pid} survived close()");
        }
    }

    #[tokio::test]
    async fn dead_server_fails_calls_cleanly() {
        // `true` exits immediately: initialize must fail, not hang.
        let err = StdioClient::start(&["true".to_string()], "dead")
            .await
            .unwrap_err();
        assert!(!format!("{err:#}").is_empty());
    }

    #[test]
    fn include_exclude_filters() {
        let tools = vec![
            McpTool {
                name: "fs_read".into(),
                description: "".into(),
                schema: serde_json::json!({}),
            },
            McpTool {
                name: "fs_write".into(),
                description: "".into(),
                schema: serde_json::json!({}),
            },
        ];
        let f = filter_tools(&tools, &["read".to_string()], &[]);
        assert_eq!(f.len(), 1);
        let f2 = filter_tools(&tools, &[], &["write".to_string()]);
        assert_eq!(f2.len(), 1);
    }
}
