# Memory

## Conversations

Every chat persists to SQLite: create, switch, rename, search, delete.
Long sessions compress into structured summaries (goals, decisions, facts
with provenance, outstanding tasks) while the database keeps the durable
record — in-memory history is capped, SQLite is not.

## Vault

Your notes stay as Markdown files where they are (default
`~/Documents/Remy Vault/`). Remy builds a full-text index over them for
retrieval during chats. The index rebuilds from the files — delete it and
it regenerates; the files are authoritative.

Diagnosing missing results:

1. Confirm the vault path in config matches where your notes are.
2. Check the note is saved as `.md` with readable text (index skips
   nothing silently — re-index and watch for errors).
3. Recall queries are keyword/full-text similarity, not vector
   embeddings — exact distinctive terms match best.

## Vault conventions

A new vault starts with core notes (`Remy/About.md`,
`Remy/Working-Context.md`, `Remy/Memory-Index.md`, …) that link to each
other — that is the pattern to follow. Connect notes with
`[[Note Title]]` (`[[Note Title|label]]` for display text,
`[[Note Title#Heading]]` for a section). Remy resolves links by title
and tracks backlinks, so link instead of duplicating.

Frontmatter Remy reads:

```yaml
---
title: "Working Context"
aliases: [Current Focus]
tags:
  - active
---
```

`title` is the canonical name links resolve to, `aliases` are extra
names, `tags` are topics. Templates in `Templates/` carry the same
shape — copy one when starting a note.

## Journal, contacts, user

- **Journal:** one file per day at `Journal/YYYY-MM-DD.md` with a `## Log`
  of timestamped lines (`- 14:30 Did X with [[Bob]].`). Log with
  `remy memory journal "Did X with [[Bob]]"` (`--date`/`--time` override;
  exact repeats are ignored, never duplicated).
- **Contacts:** one note per person in `Contacts/`, created on first
  mention (`remy memory contact "Bob"`) and linked from journals as
  `[[Bob]]` — that is how people connect to days.
- **User:** `USER.md` holds durable facts about the user (name, context,
a pointer to [[Preferences]] and `Contacts/`).

## Learning

Remy records task outcomes separately from inferred lessons. A lesson is
suggested only after **≥3 verified successes** (tests passed, operations
confirmed) with evidence, never from guesses, never involving secrets.
Lessons start **disabled** and require explicit enable; `remy learn list`
inspects them, and any lesson can be disabled or reversed.

Learned patterns can never silently override your preferences or
permissions.
