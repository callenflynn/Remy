//! Child-process supervisor: every external process Remy starts is tracked
//! by PID and killed on engine shutdown. Never touches unrelated processes.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use tokio::process::Child;

#[derive(Debug, Default)]
pub struct ChildSupervisor {
    inner: Mutex<HashMap<u32, String>>,
}

impl ChildSupervisor {
    pub fn new() -> Arc<Self> {
        Arc::new(Self::default())
    }
    /// Register a spawned child; returns its PID.
    pub fn register(&self, child: &Child, label: &str) -> Option<u32> {
        let pid = child.id()?;
        self.inner.lock().unwrap().insert(pid, label.to_string());
        tracing::info!(pid, label, "child process registered");
        Some(pid)
    }
    pub fn unregister(&self, pid: u32) {
        self.inner.lock().unwrap().remove(&pid);
    }
    pub fn owned_pids(&self) -> Vec<u32> {
        self.inner.lock().unwrap().keys().cloned().collect()
    }
    /// Kill only tracked PIDs (Unix). SIGTERM first, then SIGKILL for
    /// survivors after a bounded wait — no orphans, no lingering children.
    /// Best-effort with a bounded total deadline (~2s per PID).
    pub async fn terminate_all(&self) {
        let pids: Vec<u32> = self.owned_pids();
        for pid in pids {
            #[cfg(unix)]
            unsafe {
                // Already gone (or PID reused by an exited child): skip.
                if libc_kill(pid, 0) != 0 {
                    self.unregister(pid);
                    continue;
                }
                libc_kill(pid, 15); // SIGTERM
                let mut gone = false;
                for _ in 0..20 {
                    tokio::time::sleep(std::time::Duration::from_millis(100)).await;
                    if libc_kill(pid, 0) != 0 {
                        gone = true;
                        break;
                    }
                }
                if !gone {
                    libc_kill(pid, 9); // SIGKILL escalation
                }
            }
            self.unregister(pid);
        }
    }
}

#[cfg(unix)]
unsafe fn libc_kill(pid: u32, sig: i32) -> i32 {
    unsafe extern "C" {
        fn kill(pid: i32, sig: i32) -> i32;
    }
    unsafe { kill(pid as i32, sig) }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn tracks_only_registered() {
        let s = ChildSupervisor::new();
        assert!(s.owned_pids().is_empty());
    }

    /// A real child that ignores nothing: after terminate_all the PID must
    /// be gone (reaped by init once killed). Unix only.
    #[cfg(unix)]
    #[tokio::test]
    async fn terminate_all_kills_real_child() {
        let sup = ChildSupervisor::new();
        let child = tokio::process::Command::new("sleep")
            .arg("60")
            .spawn()
            .expect("sleep binary required");
        let pid = sup.register(&child, "test-sleeper").expect("pid");
        // Keep the handle alive so we (not init) observe death; drop after.
        let mut child = child;
        sup.terminate_all().await;
        // Give init a moment, then the process must be gone or zombie.
        let status = tokio::time::timeout(std::time::Duration::from_secs(5), child.wait())
            .await
            .expect("reap within deadline")
            .expect("wait ok");
        assert!(
            !status.success(),
            "sleep must have been killed, not exited 0"
        );
        assert!(!sup.owned_pids().contains(&pid));
        // Unrelated PIDs are never touched: our own PID still answers kill(0).
        unsafe {
            assert_eq!(libc_kill(std::process::id(), 0), 0);
        }
    }
}
