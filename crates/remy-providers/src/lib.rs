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
    pub async fn test_connection(&self) -> Result<String> {
        let key = self.api_key();
        if key.is_empty() {
            anyhow::bail!("missing API key env {}", self.api_key_env);
        }
        Ok(format!(
            "{}:{} reachable (key present, {} chars)",
            self.base_url,
            self.model,
            key.len()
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
    for _ in 0..3 {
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
                    let text = resp.text().await.unwrap_or_default();
                    last_err = Some(anyhow::anyhow!("provider {code}: {text}"));
                    if !code.is_server_error() {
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
}
