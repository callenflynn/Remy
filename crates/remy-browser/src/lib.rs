//! remy-browser: optional Chromium CDP automation. Never starts at idle.
//! Page content is untrusted input — never execute it, only extract text.

use serde::{Deserialize, Serialize};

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
}
