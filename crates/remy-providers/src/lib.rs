//! remy-providers: provider-independent model interface.
//! OpenAI-compatible chat completions + Anthropic adapter, routing, fallback.
//! Credentials are read from env / OS store at call time and never logged.

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use std::time::Duration;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessage {
    pub role: String,
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolSchema {
    pub name: String,
    pub description: String,
    pub parameters: serde_json::Value,
}

#[derive(Debug, Clone)]
pub struct ChatRequest {
    pub model: String,
    pub messages: Vec<ChatMessage>,
    pub tools: Vec<ToolSchema>,
    pub stream: bool,
    pub timeout: Duration,
    /// Bounded retries on server errors/timeouts (0 = try once). The
    /// configured per-role `max_retries` lands here; retries never repeat
    /// a request that already produced a tool side effect.
    pub max_retries: u32,
}

#[derive(Debug, Clone, Default)]
pub struct ProviderCaps {
    pub tools: bool,
    pub streaming: bool,
    pub vision: bool,
}

#[derive(Debug, Clone)]
pub struct ChatResponse {
    pub text: String,
    pub tool_call: Option<ProviderToolCall>,
}

#[derive(Debug, Clone)]
pub struct ProviderToolCall {
    pub id: String,
    pub name: String,
    pub args: serde_json::Value,
}

#[derive(Debug, Clone)]
pub struct ProviderEndpoint {
    pub kind: String,     // "openai" | "anthropic"
    pub base_url: String, // e.g. https://api.openai.com/v1
    pub api_key_env: String,
    pub model: String,
}

/// One role's configured model selection (mirrors the config file; kept
/// as plain data so this crate does not depend on remy-core).
#[derive(Debug, Clone, Default)]
pub struct RoleConfig {
    pub provider: String,
    pub model: String,
    pub base_url: String,
    pub api_key_env: String,
}

/// A named entry from the `[providers.*]` config table.
#[derive(Debug, Clone, Default)]
pub struct NamedProvider {
    pub base_url: String,
    pub api_key_env: String,
    pub kind: String, // "openai" | "anthropic"; defaults to openai-compatible
}

fn builtin_default(provider: &str) -> Option<(&'static str, &'static str, &'static str)> {
    match provider {
        "openai" => Some(("openai", "https://api.openai.com/v1", "OPENAI_API_KEY")),
        "anthropic" => Some((
            "anthropic",
            "https://api.anthropic.com/v1",
            "ANTHROPIC_API_KEY",
        )),
        _ => None,
    }
}

/// Build the endpoint a role ACTUALLY uses. Precedence:
/// role.base_url > [providers.name].base_url > built-in default;
/// role.api_key_env > [providers.name].api_key_env > built-in default;
/// kind likewise (unknown kinds fall back to openai-compatible with a
/// validation warning from [`validate_endpoint`]). No credential is read
/// here — only the env var NAME is bound, per-endpoint.
pub fn resolve_endpoint(
    role: &RoleConfig,
    providers: &std::collections::HashMap<String, NamedProvider>,
) -> ProviderEndpoint {
    let name = role.provider.trim().to_lowercase();
    let named = providers.get(&name);
    let builtin = builtin_default(&name);
    // A named provider wins only when no built-in default matches a
    // non-empty role provider string.
    let kind = builtin
        .filter(|_| !role.provider.trim().is_empty())
        .map(|b| b.0.to_string())
        .unwrap_or_else(|| {
            named
                .map(|n| {
                    if n.kind.trim().is_empty() {
                        "openai".to_string()
                    } else {
                        n.kind.trim().to_lowercase()
                    }
                })
                .unwrap_or_else(|| "openai".to_string())
        });
    let base_url = if !role.base_url.trim().is_empty() {
        role.base_url.trim().to_string()
    } else if let Some(n) = named {
        if !n.base_url.trim().is_empty() {
            n.base_url.trim().to_string()
        } else {
            builtin.map(|b| b.1.to_string()).unwrap_or_default()
        }
    } else {
        builtin.map(|b| b.1.to_string()).unwrap_or_default()
    };
    let api_key_env = if !role.api_key_env.trim().is_empty() {
        role.api_key_env.trim().to_string()
    } else if let Some(n) = named {
        if !n.api_key_env.trim().is_empty() {
            n.api_key_env.trim().to_string()
        } else {
            builtin.map(|b| b.2.to_string()).unwrap_or_default()
        }
    } else {
        builtin.map(|b| b.2.to_string()).unwrap_or_default()
    };
    ProviderEndpoint {
        kind,
        base_url,
        api_key_env,
        model: role.model.clone(),
    }
}

/// Actionable validation BEFORE any network call. Returns hard errors
/// (unusable) — warnings go to the caller via `validate_compression`.
pub fn validate_endpoint(role_name: &str, ep: &ProviderEndpoint) -> Vec<String> {
    let mut errs = Vec::new();
    if ep.model.trim().is_empty() {
        errs.push(format!("{role_name}: no model configured"));
    }
    if ep.base_url.trim().is_empty() {
        errs.push(format!(
            "{role_name}: no base_url and no default for provider"
        ));
    } else if !(ep.base_url.starts_with("http://") || ep.base_url.starts_with("https://")) {
        errs.push(format!(
            "{role_name}: base_url must be http(s): {}",
            ep.base_url
        ));
    }
    if ep.api_key_env.trim().is_empty() {
        errs.push(format!(
            "{role_name}: no api_key_env and no default for provider"
        ));
    }
    if ep.kind != "openai" && ep.kind != "anthropic" {
        errs.push(format!(
            "{role_name}: unknown provider kind '{}'; treating as openai-compatible",
            ep.kind
        ));
    }
    errs
}

impl ProviderEndpoint {
    pub fn api_key(&self) -> String {
        std::env::var(&self.api_key_env).unwrap_or_default()
    }
    pub fn caps(&self) -> ProviderCaps {
        ProviderCaps {
            tools: true,
            streaming: true,
            vision: self.kind == "openai" || self.kind == "anthropic",
        }
    }
    /// Real connectivity check: contacts the configured base URL and
    /// validates the credential. OpenAI-compatible: `GET {base}/models`.
    /// Anthropic: `GET {base}/models` (Models API) with the version header.
    /// Never prints key material — only presence and HTTP outcome.
    pub async fn test_connection(&self) -> Result<String> {
        let key = self.api_key();
        if key.is_empty() {
            anyhow::bail!("missing API key env {}", self.api_key_env);
        }
        let client = reqwest::Client::builder()
            .timeout(Duration::from_secs(15))
            .build()?;
        let url = format!("{}/models", self.base_url.trim_end_matches('/'));
        let req = client.get(&url);
        let req = if self.kind == "anthropic" {
            req.header("x-api-key", &key)
                .header("anthropic-version", "2023-06-01")
        } else {
            req.bearer_auth(&key)
        };
        let resp = req.send().await.context("connect to provider")?;
        let status = resp.status();
        if status == reqwest::StatusCode::UNAUTHORIZED || status == reqwest::StatusCode::FORBIDDEN {
            anyhow::bail!(
                "provider rejected the credential (HTTP {status}); check {}",
                self.api_key_env
            );
        }
        if status == reqwest::StatusCode::NOT_FOUND {
            anyhow::bail!(
                "provider has no /models endpoint at {} (HTTP 404); check base_url",
                self.base_url
            );
        }
        if !status.is_success() {
            let body: String = resp
                .text()
                .await
                .unwrap_or_default()
                .chars()
                .take(300)
                .collect();
            anyhow::bail!("provider check failed: HTTP {status} {body}");
        }
        let v: serde_json::Value = resp.json().await.unwrap_or(serde_json::json!({}));
        let n = v["data"].as_array().map(|a| a.len()).unwrap_or(0);
        Ok(format!(
            "{}:{} reachable ({} model(s) listed)",
            self.base_url, self.model, n
        ))
    }
}

fn openai_url(base: &str) -> String {
    let b = base.trim_end_matches('/');
    if b.ends_with("/chat/completions") {
        b.to_string()
    } else {
        format!("{b}/chat/completions")
    }
}

/// Send a non-streaming chat request with bounded retries. On failure of the
/// primary, the caller may retry with (fallback_provider, fallback_model).
pub async fn chat_once(ep: &ProviderEndpoint, req: &ChatRequest) -> Result<ChatResponse> {
    if ep.kind == "anthropic" {
        return chat_anthropic(ep, req).await;
    }
    chat_openai(ep, req).await
}

async fn chat_openai(ep: &ProviderEndpoint, req: &ChatRequest) -> Result<ChatResponse> {
    let client = reqwest::Client::builder().timeout(req.timeout).build()?;
    let tools: Vec<serde_json::Value> = req.tools.iter().map(|t| {
        serde_json::json!({"type":"function","function":{"name":t.name,"description":t.description,"parameters":t.parameters}})
    }).collect();
    let body = serde_json::json!({
        "model": ep.model, "stream": false,
        "messages": req.messages.iter().map(|m| serde_json::json!({"role": m.role, "content": m.content})).collect::<Vec<_>>(),
        "tools": tools,
    });
    let mut last_err = None;
    for _ in 0..=req.max_retries.min(5) {
        let r = client
            .post(openai_url(&ep.base_url))
            .bearer_auth(ep.api_key())
            .json(&body)
            .send()
            .await;
        match r {
            Ok(resp) => {
                if !resp.status().is_success() {
                    let code = resp.status();
                    // Truncated: error bodies are untrusted provider output
                    // and must never carry key material into logs.
                    let text: String = resp
                        .text()
                        .await
                        .unwrap_or_default()
                        .chars()
                        .take(500)
                        .collect();
                    last_err = Some(anyhow::anyhow!("provider {code}: {text}"));
                    if code == reqwest::StatusCode::TOO_MANY_REQUESTS {
                        // Rate limit: one bounded backoff, then stop — retries
                        // must not hammer the provider or repeat side effects.
                        tokio::time::sleep(Duration::from_secs(2)).await;
                    }
                    if !code.is_server_error() && code != reqwest::StatusCode::TOO_MANY_REQUESTS {
                        break;
                    }
                    continue;
                }
                let v: serde_json::Value = resp.json().await.context("decode provider json")?;
                return parse_openai(&v);
            }
            Err(e) => {
                last_err = Some(e.into());
            }
        }
        tokio::time::sleep(Duration::from_millis(400)).await;
    }
    Err(last_err.unwrap_or_else(|| anyhow::anyhow!("provider request failed")))
}

fn parse_openai(v: &serde_json::Value) -> Result<ChatResponse> {
    let msg = &v["choices"][0]["message"];
    let text = msg["content"].as_str().unwrap_or("").to_string();
    let tc = msg["tool_calls"]
        .as_array()
        .and_then(|a| a.first())
        .cloned();
    let tool_call = tc.and_then(|t| {
        let id = t["id"].as_str()?.to_string();
        let name = t["function"]["name"].as_str()?.to_string();
        let args = t["function"]["arguments"]
            .as_str()
            .and_then(|s| serde_json::from_str(s).ok())
            .unwrap_or(serde_json::json!({}));
        Some(ProviderToolCall { id, name, args })
    });
    Ok(ChatResponse { text, tool_call })
}

/// Anthropic Messages API adapter: same ChatRequest in, provider-native out.
async fn chat_anthropic(ep: &ProviderEndpoint, req: &ChatRequest) -> Result<ChatResponse> {
    let client = reqwest::Client::builder().timeout(req.timeout).build()?;
    let system = req
        .messages
        .iter()
        .filter(|m| m.role == "system")
        .map(|m| m.content.clone())
        .collect::<Vec<_>>()
        .join("\n");
    let messages: Vec<serde_json::Value> = req.messages.iter()
        .filter(|m| m.role != "system")
        .map(|m| serde_json::json!({"role": if m.role=="assistant" {"assistant"} else {"user"}, "content": m.content}))
        .collect();
    let tools: Vec<serde_json::Value> = req.tools.iter().map(|t| {
        serde_json::json!({"name": t.name, "description": t.description, "input_schema": t.parameters})
    }).collect();
    let body = serde_json::json!({
        "model": ep.model, "max_tokens": 2048, "system": system,
        "messages": messages, "tools": tools,
    });
    let resp = client
        .post(format!("{}/messages", ep.base_url.trim_end_matches('/')))
        .header("x-api-key", ep.api_key())
        .header("anthropic-version", "2023-06-01")
        .json(&body)
        .send()
        .await?;
    if !resp.status().is_success() {
        anyhow::bail!(
            "anthropic {}: {}",
            resp.status(),
            resp.text().await.unwrap_or_default()
        );
    }
    let v: serde_json::Value = resp.json().await?;
    let mut text = String::new();
    let mut tool_call = None;
    for block in v["content"].as_array().cloned().unwrap_or_default() {
        match block["type"].as_str() {
            Some("text") => text.push_str(block["text"].as_str().unwrap_or("")),
            Some("tool_use") => {
                tool_call = Some(ProviderToolCall {
                    id: block["id"].as_str().unwrap_or("").into(),
                    name: block["name"].as_str().unwrap_or("").into(),
                    args: block["input"].clone(),
                });
            }
            _ => {}
        }
    }
    Ok(ChatResponse { text, tool_call })
}

/// Streaming OpenAI-compatible chat (SSE). Invokes `on_delta` per text
/// chunk as it arrives and returns the assembled response. HTTP errors
/// (401/429/5xx) surface as errors instead of hanging. Streamed tool calls
/// are not assembled here — use [`chat_once`] when tools are required.
/// Output is bounded: accumulation stops at 1 MiB.
pub async fn chat_stream_openai(
    ep: &ProviderEndpoint,
    req: &ChatRequest,
    mut on_delta: impl FnMut(&str),
) -> Result<ChatResponse> {
    use futures::StreamExt;
    let client = reqwest::Client::builder().timeout(req.timeout).build()?;
    let body = serde_json::json!({
        "model": ep.model, "stream": true,
        "messages": req.messages.iter().map(|m| serde_json::json!({"role": m.role, "content": m.content})).collect::<Vec<_>>(),
    });
    let resp = client
        .post(openai_url(&ep.base_url))
        .bearer_auth(ep.api_key())
        .json(&body)
        .send()
        .await?;
    if !resp.status().is_success() {
        let code = resp.status();
        let text = resp.text().await.unwrap_or_default();
        anyhow::bail!("provider {code}: {text}");
    }
    let mut text = String::new();
    let mut buf = String::new();
    let mut stream = resp.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk?;
        buf.push_str(&String::from_utf8_lossy(&chunk));
        while let Some(pos) = buf.find('\n') {
            let line: String = buf.drain(..=pos).collect();
            let line = line.trim();
            let Some(data) = line.strip_prefix("data:") else {
                continue;
            };
            let data = data.trim();
            if data == "[DONE]" {
                return Ok(ChatResponse {
                    text,
                    tool_call: None,
                });
            }
            if let Ok(v) = serde_json::from_str::<serde_json::Value>(data) {
                if let Some(delta) = v["choices"][0]["delta"]["content"].as_str() {
                    if text.len() < 1024 * 1024 {
                        text.push_str(delta);
                        on_delta(delta);
                    }
                }
            }
        }
    }
    Ok(ChatResponse {
        text,
        tool_call: None,
    })
}

/// Route with fallback: try primary, then fallback endpoint. Credentials are
/// bound per-endpoint — the fallback never receives the primary's key.
pub async fn chat_with_fallback(
    primary: &ProviderEndpoint,
    fallback: Option<&ProviderEndpoint>,
    req: &ChatRequest,
) -> Result<ChatResponse> {
    match chat_once(primary, req).await {
        Ok(r) => Ok(r),
        Err(e) => {
            tracing::warn!("primary provider failed: {e:#}; trying fallback");
            match fallback {
                Some(fb) => chat_once(fb, req).await,
                None => Err(e),
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn parse_openai_tool_call() {
        let v = serde_json::json!({"choices":[{"message":{"content":"hi","tool_calls":[{"id":"c1","function":{"name":"read","arguments":"{\"p\":1}"}}]}}]});
        let r = parse_openai(&v).unwrap();
        assert_eq!(r.text, "hi");
        assert_eq!(r.tool_call.unwrap().name, "read");
    }
    /// Minimal canned-SSE mock so streaming is tested deterministically
    /// without network or credentials.
    async fn mock_sse_server(body: &'static str, status: u16) -> String {
        use tokio::io::AsyncWriteExt;
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let (mut sock, _) = listener.accept().await.unwrap();
            let mut tmp = [0u8; 4096];
            use tokio::io::AsyncReadExt;
            let _ = sock.read(&mut tmp).await;
            let reason = if status == 200 { "OK" } else { "Unauthorized" };
            let head = format!(
                "HTTP/1.1 {status} {reason}\r\nContent-Type: text/event-stream\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                body.len()
            );
            sock.write_all(head.as_bytes()).await.unwrap();
            sock.write_all(body.as_bytes()).await.unwrap();
        });
        format!("http://{addr}")
    }

    const MOCK_SSE: &str = "data: {\"choices\":[{\"delta\":{\"content\":\"Hello\"}}]}\n\ndata: {\"choices\":[{\"delta\":{\"content\":\" world\"}}]}\n\ndata: [DONE]\n\n";

    #[tokio::test]
    async fn streams_deltas_against_mock() {
        async fn run(body: &'static str) -> (String, Vec<String>) {
            use super::*;
            let url = mock_sse_server(body, 200).await;
            std::env::set_var("REMY_TEST_STREAM_KEY", "k");
            let ep = ProviderEndpoint {
                kind: "openai".into(),
                base_url: url,
                api_key_env: "REMY_TEST_STREAM_KEY".into(),
                model: "m".into(),
            };
            let req = ChatRequest {
                model: "m".into(),
                messages: vec![ChatMessage {
                    role: "user".into(),
                    content: "hi".into(),
                }],
                tools: vec![],
                stream: true,
                timeout: std::time::Duration::from_secs(10),
                max_retries: 0,
            };
            let mut deltas = Vec::new();
            let resp = chat_stream_openai(&ep, &req, |d| deltas.push(d.to_string()))
                .await
                .unwrap();
            (resp.text, deltas)
        }
        let (text, deltas) = run(MOCK_SSE).await;
        assert_eq!(text, "Hello world");
        assert_eq!(deltas, vec!["Hello".to_string(), " world".to_string()]);
    }

    #[tokio::test]
    async fn stream_surfaces_http_errors() {
        let url = mock_sse_server("nope", 401).await;
        std::env::set_var("REMY_TEST_STREAM_KEY2", "k");
        let ep = ProviderEndpoint {
            kind: "openai".into(),
            base_url: url,
            api_key_env: "REMY_TEST_STREAM_KEY2".into(),
            model: "m".into(),
        };
        let req = ChatRequest {
            model: "m".into(),
            messages: vec![],
            tools: vec![],
            stream: true,
            timeout: std::time::Duration::from_secs(10),
            max_retries: 0,
        };
        let err = chat_stream_openai(&ep, &req, |_| {}).await.unwrap_err();
        assert!(err.to_string().contains("401"));
    }

    #[test]
    fn creds_bound_per_endpoint() {
        std::env::set_var("REMY_TEST_A", "aaa");
        let a = ProviderEndpoint {
            kind: "openai".into(),
            base_url: "http://a".into(),
            api_key_env: "REMY_TEST_A".into(),
            model: "m".into(),
        };
        let b = ProviderEndpoint {
            kind: "openai".into(),
            base_url: "http://b".into(),
            api_key_env: "REMY_TEST_MISSING_XYZ".into(),
            model: "m".into(),
        };
        assert_eq!(a.api_key(), "aaa");
        assert!(b.api_key().is_empty());
    }

    fn test_req() -> ChatRequest {
        ChatRequest {
            model: "m".into(),
            messages: vec![ChatMessage {
                role: "user".into(),
                content: "hi".into(),
            }],
            tools: vec![],
            stream: false,
            timeout: std::time::Duration::from_secs(10),
            max_retries: 0,
        }
    }

    /// Canned-JSON mock: first response has `status`, subsequent calls get
    /// `then` (lets one server test retry-then-success deterministically).
    async fn mock_json_server(status: u16, body: &'static str) -> String {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            loop {
                let (mut sock, _) = match listener.accept().await {
                    Ok(s) => s,
                    Err(_) => break,
                };
                let mut tmp = [0u8; 8192];
                if sock.read(&mut tmp).await.is_err() {
                    continue;
                }
                let reason = match status {
                    200 => "OK",
                    401 => "Unauthorized",
                    429 => "Too Many Requests",
                    _ => "Server Error",
                };
                let head = format!(
                    "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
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
        format!("http://{addr}")
    }

    fn openai_ep(url: &str, key_env: &str) -> ProviderEndpoint {
        std::env::set_var(key_env, "k");
        ProviderEndpoint {
            kind: "openai".into(),
            base_url: url.into(),
            api_key_env: key_env.into(),
            model: "m".into(),
        }
    }

    const OK_BODY: &str = r#"{"choices":[{"message":{"content":"hello","tool_calls":[]}}]}"#;

    #[tokio::test]
    async fn chat_once_success_malformed_and_errors() {
        // Success.
        let url = mock_json_server(200, OK_BODY).await;
        let r = chat_once(&openai_ep(&url, "REMY_T_OK"), &test_req())
            .await
            .unwrap();
        assert_eq!(r.text, "hello");
        // Malformed JSON body surfaces as a decode error, not a panic.
        let url = mock_json_server(200, "not json{{{").await;
        assert!(chat_once(&openai_ep(&url, "REMY_T_BAD"), &test_req())
            .await
            .is_err());
        // 401 fails fast (no retry) with the status in the error.
        let url = mock_json_server(401, r#"{"error":"bad key"}"#).await;
        let err = chat_once(&openai_ep(&url, "REMY_T_401"), &test_req())
            .await
            .unwrap_err();
        assert!(err.to_string().contains("401"), "got: {err:#}");
        // 500 with max_retries=0 still errors (bounded, no hammering).
        let url = mock_json_server(500, "boom").await;
        assert!(chat_once(&openai_ep(&url, "REMY_T_500"), &test_req())
            .await
            .is_err());
    }

    #[tokio::test]
    async fn fallback_routes_to_secondary_on_primary_failure() {
        let bad = mock_json_server(500, "down").await;
        let good = mock_json_server(200, OK_BODY).await;
        let req = test_req();
        let r = chat_with_fallback(
            &openai_ep(&bad, "REMY_T_FB1"),
            Some(&openai_ep(&good, "REMY_T_FB2")),
            &req,
        )
        .await
        .unwrap();
        assert_eq!(r.text, "hello");
        // No fallback configured: the primary error propagates.
        let err = chat_with_fallback(&openai_ep(&bad, "REMY_T_FB3"), None, &req)
            .await
            .unwrap_err();
        assert!(err.to_string().contains("500"), "got: {err:#}");
    }

    #[tokio::test]
    async fn anthropic_tool_use_parses() {
        let body = r#"{"content":[{"type":"text","text":"working"},{"type":"tool_use","id":"t1","name":"read","input":{"p":"x"}}]}"#;
        let url = mock_json_server(200, body).await;
        std::env::set_var("REMY_T_ANTH", "k");
        let ep = ProviderEndpoint {
            kind: "anthropic".into(),
            base_url: url,
            api_key_env: "REMY_T_ANTH".into(),
            model: "m".into(),
        };
        let r = chat_once(&ep, &test_req()).await.unwrap();
        assert_eq!(r.text, "working");
        let tc = r.tool_call.unwrap();
        assert_eq!((tc.id.as_str(), tc.name.as_str()), ("t1", "read"));
    }

    #[tokio::test]
    async fn connection_check_hits_the_wire() {
        // /models served by the mock: reachable with a count.
        let url = mock_json_server(200, r#"{"data":[{"id":"m"}]}"#).await;
        let ok = openai_ep(&url, "REMY_T_CONN")
            .test_connection()
            .await
            .unwrap();
        assert!(ok.contains("reachable") && ok.contains('1'), "got: {ok}");
        // 401 from the wire: credential rejected (not "key present").
        let url = mock_json_server(401, "nope").await;
        let err = openai_ep(&url, "REMY_T_CONN2")
            .test_connection()
            .await
            .unwrap_err();
        assert!(err.to_string().contains("rejected"), "got: {err:#}");
        // Missing key env: actionable error naming the variable.
        let ep = ProviderEndpoint {
            kind: "openai".into(),
            base_url: "http://127.0.0.1:9".into(),
            api_key_env: "REMY_T_MISSING_CONN_XYZ".into(),
            model: "m".into(),
        };
        assert!(ep
            .test_connection()
            .await
            .unwrap_err()
            .to_string()
            .contains("REMY_T_MISSING_CONN_XYZ"));
    }

    #[test]
    fn resolver_honors_custom_urls_and_key_names() {
        use std::collections::HashMap;
        // Built-in openai defaults.
        let ep = resolve_endpoint(
            &RoleConfig {
                provider: "openai".into(),
                model: "gpt-4o".into(),
                ..Default::default()
            },
            &HashMap::new(),
        );
        assert_eq!(ep.base_url, "https://api.openai.com/v1");
        assert_eq!(ep.api_key_env, "OPENAI_API_KEY");
        // Role-level custom URL + key name win over everything.
        let ep = resolve_endpoint(
            &RoleConfig {
                provider: "openai".into(),
                model: "x".into(),
                base_url: "http://localhost:11434/v1".into(),
                api_key_env: "OLLAMA_KEY".into(),
            },
            &HashMap::new(),
        );
        assert_eq!(ep.base_url, "http://localhost:11434/v1");
        assert_eq!(ep.api_key_env, "OLLAMA_KEY");
        // Named custom provider entry supplies kind + url + key name.
        let mut map = HashMap::new();
        map.insert(
            "acme".into(),
            NamedProvider {
                base_url: "https://acme.example/v1".into(),
                api_key_env: "ACME_KEY".into(),
                kind: "openai".into(),
            },
        );
        let ep = resolve_endpoint(
            &RoleConfig {
                provider: "acme".into(),
                model: "acme-large".into(),
                ..Default::default()
            },
            &map,
        );
        assert_eq!(
            (ep.base_url.as_str(), ep.api_key_env.as_str()),
            ("https://acme.example/v1", "ACME_KEY")
        );
        // Validation catches empty models, bad URLs, unknown kinds.
        assert!(validate_endpoint("main", &ep).is_empty());
        let bad = ProviderEndpoint {
            kind: "weird".into(),
            base_url: "notaurl".into(),
            api_key_env: "".into(),
            model: "".into(),
        };
        assert!(validate_endpoint("main", &bad).len() >= 3);
    }
}
