//! Coordinated engine shutdown contract (§2.2).

use tokio::sync::broadcast;

/// Ordered shutdown phases.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum ShutdownPhase {
    StopAcceptingTurns = 0,
    StopSubagentsAndTools = 1,
    CancelTasks = 2,
    FailClosedApprovals = 3,
    CancelScheduled = 4,
    DisconnectMessaging = 5,
    CloseMcp = 6,
    StopBrowser = 7,
    TerminateChildren = 8,
    FlushState = 9,
    CloseDatabases = 10,
    ReleaseLocks = 11,
}

/// Broadcasts shutdown; each module subscribes and finishes its phase
/// within a bounded deadline.
#[derive(Debug)]
pub struct ShutdownCoordinator {
    tx: broadcast::Sender<ShutdownPhase>,
}

impl ShutdownCoordinator {
    pub fn new() -> (Self, broadcast::Receiver<ShutdownPhase>) {
        let (tx, rx) = broadcast::channel(16);
        (Self { tx }, rx)
    }
    pub fn subscribe(&self) -> broadcast::Receiver<ShutdownPhase> {
        self.tx.subscribe()
    }
    pub async fn shutdown(&self) {
        use ShutdownPhase::*;
        for phase in [
            StopAcceptingTurns,
            StopSubagentsAndTools,
            CancelTasks,
            FailClosedApprovals,
            CancelScheduled,
            DisconnectMessaging,
            CloseMcp,
            StopBrowser,
            TerminateChildren,
            FlushState,
            CloseDatabases,
            ReleaseLocks,
        ] {
            let _ = self.tx.send(phase);
            tokio::time::sleep(std::time::Duration::from_millis(10)).await;
        }
    }
}
