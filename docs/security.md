# Security

One gate (`remy-security`): classify -> prohibit / allow / approval-queue.
The model never executes. The executor is unreachable before Allow.

- Deny, timeout, missing UI, lost state: fail closed (unexecuted).
- Approvals bind exact (tool, args); changed targets need re-approval; no reuse.
- Denied operations are never retried via another tool/subagent (enforced in
  `AgentLoop`: Deny records a message and continues; no silent re-dispatch).
- Checkpoints (`.remy-ckpt`) before significant file mods; `rollback` restores.
- Discord: sender ID checked before content touches the agent; unapproved
  bodies/attachments are dropped, never stored. Dangerous messaging actions
  need local approval.
- MCP/browser content is untrusted input.
