//! Browser tools over a live [`crate::Client`]: navigate / snapshot /
//! evaluate / screenshot. Registered explicitly (only when CDP is
//! configured) and always gated — `browser_*` requires approval.

use super::Client;
use anyhow::Result;
use remy_tools::{Tool, ToolCtx, ToolDef};
use std::sync::Arc;
use std::time::Duration;

fn timeout_secs(args: &serde_json::Value) -> Duration {
    Duration::from_secs(
        args.get("timeout_secs")
            .and_then(|v| v.as_u64())
            .unwrap_or(30)
            .clamp(1, 300),
    )
}

fn check_url(url: &str) -> Result<()> {
    if url.starts_with("http://") || url.starts_with("https://") {
        Ok(())
    } else {
        anyhow::bail!("refusing non-http(s) navigation: {url}")
    }
}

/// Build the browser tool set over a live CDP [`Client`]. The caller
/// (engine startup) connects only when a CDP endpoint is configured;
/// with no endpoint these tools are never registered, so the agent
/// cannot invoke a browser that isn't there.
pub fn all_tools(client: Arc<Client>) -> Vec<Arc<dyn Tool>> {
    vec![
        Arc::new(Navigate {
            client: client.clone(),
        }),
        Arc::new(Snapshot {
            client: client.clone(),
        }),
        Arc::new(Evaluate {
            client: client.clone(),
        }),
        Arc::new(Screenshot { client }),
    ]
}

struct Navigate {
    client: Arc<Client>,
}
#[async_trait::async_trait]
impl Tool for Navigate {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "browser_navigate".into(),
            description: "Navigate the browser tab to an http(s) URL".into(),
            parameters: serde_json::json!({"type":"object","required":["url"],"properties":{"url":{"type":"string"},"timeout_secs":{"type":"integer"}}}),
            needs_approval: true,
            timeout_secs: 60,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        let url = args
            .get("url")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing string arg url"))?;
        check_url(url)?;
        let frame = self.client.navigate(url, timeout_secs(&args)).await?;
        Ok(format!("navigated (frame {frame})"))
    }
}

struct Snapshot {
    client: Arc<Client>,
}
#[async_trait::async_trait]
impl Tool for Snapshot {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "browser_snapshot".into(),
            description: "Extract readable text from the current page (untrusted)".into(),
            parameters: serde_json::json!({"type":"object","properties":{"timeout_secs":{"type":"integer"}}}),
            needs_approval: true,
            timeout_secs: 60,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        Ok(self.client.snapshot(timeout_secs(&args)).await?)
    }
}

struct Evaluate {
    client: Arc<Client>,
}
#[async_trait::async_trait]
impl Tool for Evaluate {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "browser_evaluate".into(),
            description: "Evaluate JS in the page; returns the value (untrusted)".into(),
            parameters: serde_json::json!({"type":"object","required":["js"],"properties":{"js":{"type":"string"},"timeout_secs":{"type":"integer"}}}),
            needs_approval: true,
            timeout_secs: 60,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        let js = args
            .get("js")
            .and_then(|v| v.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing string arg js"))?;
        Ok(self
            .client
            .evaluate(js, timeout_secs(&args))
            .await?
            .to_string())
    }
}

struct Screenshot {
    client: Arc<Client>,
}
#[async_trait::async_trait]
impl Tool for Screenshot {
    fn def(&self) -> ToolDef {
        ToolDef {
            name: "browser_screenshot".into(),
            description: "Capture a PNG screenshot (base64)".into(),
            parameters: serde_json::json!({"type":"object","properties":{"timeout_secs":{"type":"integer"}}}),
            needs_approval: true,
            timeout_secs: 60,
        }
    }
    async fn run(&self, args: serde_json::Value, ctx: &ToolCtx) -> Result<String> {
        if ctx.cancelled() {
            anyhow::bail!("cancelled");
        }
        Ok(self.client.screenshot(timeout_secs(&args)).await?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn non_http_navigation_refused() {
        assert!(check_url("file:///etc/passwd").is_err());
        assert!(check_url("javascript:alert(1)").is_err());
        assert!(check_url("https://example.com").is_ok());
    }

    /// Registration shape: all four tools exist, all need approval, and
    /// they run over a real (mock) CDP connection.
    #[tokio::test]
    async fn all_tools_register_against_mock_cdp() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let (sock, _) = listener.accept().await.unwrap();
            let mut ws = tokio_tungstenite::accept_async(sock).await.unwrap();
            use futures::StreamExt;
            // Hold the session; tools only need a live connection.
            while ws.next().await.is_some() {}
        });
        let client = Client::connect(&format!("ws://{addr}")).await.unwrap();
        let tools = all_tools(client);
        assert_eq!(tools.len(), 4);
        let mut names: Vec<String> = tools.iter().map(|t| t.def().name.clone()).collect();
        names.sort();
        assert_eq!(
            names,
            [
                "browser_evaluate",
                "browser_navigate",
                "browser_screenshot",
                "browser_snapshot"
            ]
        );
        assert!(tools.iter().all(|t| t.def().needs_approval));
    }
}
