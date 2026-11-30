---
name: lexicon-capture
description: Save an agent chat to the Lexicon vault after a notable session
---

# Lexicon capture

Use after a notable agent session, or when asked to save or log a chat.
Run commands from the vault root.

From Claude Code, pass the session transcript:

```bash
lexicon capture --kind chat --origin claude-code --input "$HOME/.claude/projects/<project>/<session>.jsonl"
```

From Codex, pass the rollout file:

```bash
lexicon capture --kind chat --origin codex --input "${CODEX_HOME:-$HOME/.codex}/sessions/<rollout>.jsonl"
```

From Cursor, pass the exported transcript (plus the chat ID when the
file does not carry one), or the saved CLI stream:

```bash
lexicon capture --kind chat --origin cursor-ide --input chat-export.md --id <chat-uuid>
lexicon capture --kind chat --origin cursor-cli --input stream.jsonl
```

`--input -` reads the export from stdin. Capture reports the note path;
recapturing unchanged content returns the same path.

MCP equivalent: `lexicon_capture`.
See `docs/SETUP.md` for the full capture list.
