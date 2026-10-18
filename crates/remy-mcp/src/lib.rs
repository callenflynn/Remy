//! remy-mcp: MCP clients (local stdio + remote HTTP). Discovery, filtering,
//! timeouts. MCP tools execute through the same security gate.

use anyhow::Result;
use serde::{Deserialize, Serialize};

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

#[cfg(test)]
mod tests {
    use super::*;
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
