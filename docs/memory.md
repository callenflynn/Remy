# Memory (Obsidian-first)

Vault is the source of truth; SQLite FTS (`notes_fts`) is a rebuildable index.
First run: pick existing vault / new dir / default `~/Documents/Remy Vault/`.
Existing vaults are preserved; default seeds never overwrite.

Structure: Remy/ Knowledge/ Projects/ Lists/ Journal/ Sessions/ Skills/
Reviews/{Daily,Weekly,Monthly} Inbox/ Archive/ Templates/.

Learning: auto (verified low-risk facts only, never secrets/guesses) /
review (propose) / manual. Writes are atomic (read -> smallest change ->
temp+rename -> verify -> checkpoint -> index -> report).
Consolidation proposes merges only on strong overlap; uncertain pairs are
kept + flagged. Rollback via `.md.bak`.
