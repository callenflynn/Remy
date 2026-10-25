# Tools and security

## One gate

`remy-security` is the single enforcement point: every proposed action is
classified, then **prohibited**, **allowed**, or **queued for approval**.
The model never executes; the executor is unreachable before Allow.

- Deny, timeout, missing UI, lost state: **fail closed** (unexecuted).
- Approvals bind the exact **(tool, arguments)**. Changed targets need
  re-approval. Approvals expire and cannot be reused or transferred.
- Denied operations are never retried via another tool or subagent.
- Every execution path uses the gate: agents, subagents, scheduled jobs,
  plugins, skills, MCP tools, and browser automation.

## Tool capabilities

- **Filesystem:** list, read, search, create, edit, patch, diff — with
  traversal/symlink protection, checkpoints before significant mods, and
  `rollback` to restore.
- **Terminal:** run executables with fixed argv (no shell) where possible;
  shell strings gated conservatively. Timeouts, process supervision,
  bounded output.
- **Productivity, browser, messaging, MCP:** registered only when
  configured, each call approval-gated like any other tool.

## Filesystem and shell safety

Paths cannot escape the permitted roots (traversal and symlink escapes
refused). Deletion and overwrite paths snapshot first where configured.
Secrets are redacted from logs and diagnostics; keys never appear in
argv, manifests, or stored rows.

## MCP, plugin, and browser boundaries

- MCP tools cannot shadow built-ins or bypass the gate.
- Plugin risky capabilities (shell/network/fs-write/discord/browser/
  subagent) require explicit approval at execution time; plugins do not
  receive secrets by default.
- Browser page content is treated as **untrusted input**, never as
  instructions.
- Discord sender IDs are checked before content touches the agent;
  unapproved bodies/attachments are dropped, never stored.

## Honest limits

- Plugins are **not OS-sandboxed** — approval gating is policy
  enforcement, not isolation.
- The checksum/update model proves integrity in transit, not builder
  identity (signature verification is future work).
- The gate cannot stop you from approving something unwise — it makes
  the exact operation, target, and risk visible first.

Adversarial tests (shell injection, stale/altered approvals, path
traversal, symlink escapes, untrusted MCP actions, secret leakage) run
against the real registry and executor.
