# Compression (conversation)

`remy-compression` estimates ALL prompt parts (system, global context,
history, tool schemas+results, memory, skills) at ~4 chars/token +12% margin.
Before each model request: if estimate+reserve >= threshold -> compress.

Flow: pause that conversation only (per-conversation lock) -> snapshot ->
protect recent N + ALL pending tool messages -> summarize older with the
dedicated compression model (independently configured; changing main never
silently changes it) -> validate+persist checkpoint -> resume.

Summaries are structured (goals, instructions, context, decisions, facts,
constraints, verbatim identifiers, commands+results, errors, approaches,
tasks, questions, tool outcomes, note refs, provenance). Originals stay in
SQLite; `/compress`, `/usage`, `/compression` + GUI panel inspect/restore.
Failures: bounded retries -> fallback model -> local extractive fallback ->
report + manual handoff. Never silent-truncate, never re-execute side effects.
