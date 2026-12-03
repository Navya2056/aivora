# Personal memory: a self-hosted Dray

One memory shared by your AI tools, kept on this PC. Claude Code sessions are saved automatically when they
end; Claude Code, Claude Desktop and OpenCode stand-ins can all search it.

## What gets saved

When a Claude Code session ends, the `SessionEnd` hook runs `scripts/AIVORA.py capture --hook`. It reads the
session transcript and stores **one memory per session**:

- title (the session's name, or your first request)
- folder, start and end time
- your requests (up to 15, each trimmed to 400 characters)
- files that were edited (Edit / Write / MultiEdit / NotebookEdit)
- the last assistant message (up to 1,500 characters)

Not saved: tool output, subagent conversations, system reminders, file contents.
If the same session is captured again (for example after resuming it), the new memory **replaces** the old one.

## Where it goes

- Folder is a registered AIVORA project repo → that project (e.g. `AIVORA`, `showroom`).
- Anything else → the `personal` project.
- Stored in `%USERPROFILE%\.aivora\AIVORA.db` (SQLite). Nothing is sent anywhere else.
  Embeddings come from the local Ollama `nomic-embed-text` model (hash fallback if Ollama is off).

## Secrets

Every memory, whatever writes it, passes through `app/memory/redact.py` first. Bearer tokens, AIVORA
tokens, `sk-` API keys, GitHub and AWS keys, Slack tokens, private-key blocks and `password=` /
`token:` / `api_key` style values become `[REDACTED]`. This is pattern-based, so treat it as a safety net
rather than a guarantee: don't paste secrets into chats.

## Searching it

| From | How |
|---|---|
| Claude Code | MCP server `AIVORA` (user scope). Tool `recall(query)` searches all of the agent's projects; `memory_search(project_id, query)` searches one |
| Claude Desktop | `claude_desktop_config.json` → `AIVORA` runs `scripts/AIVORA_mcp_stdio.py --agent claude` (a stdio bridge). Restart Claude Desktop after adding it |
| REST | `POST /api/v1/memories/recall {"query": "...", "top_k": 8}` with an agent or owner token |
| Dashboard | Memory tab |

Each agent only sees projects it belongs to; `claude` and `opencode` belong to `personal`.

## Config snippets

Claude Code `%USERPROFILE%\.claude\settings.json`:

```json
"SessionEnd": [ { "hooks": [ { "type": "command",
  "command": "\"%USERPROFILE%/OneDrive/Desktop/OpenCode/AIVORA/backend/.venv/Scripts/python.exe\" \"%USERPROFILE%/OneDrive/Desktop/OpenCode/AIVORA/scripts/AIVORA.py\" capture --hook" } ] } ]
```

Claude Desktop `%APPDATA%\Claude\claude_desktop_config.json`:

```json
"AIVORA": {
  "command": "C:\\Users\\navya\\OneDrive\\Desktop\\OpenCode\\AIVORA\\backend\\.venv\\Scripts\\python.exe",
  "args": ["C:\\Users\\navya\\OneDrive\\Desktop\\OpenCode\\AIVORA\\scripts\\AIVORA_mcp_stdio.py", "--agent", "claude"]
}
```

Save an older session by hand:
`backend\.venv\Scripts\python.exe scripts\AIVORA.py capture --transcript <path-to-session.jsonl>`

## Not built (yet)

Saving ChatGPT / Gemini / Grok **website** chats needs a browser extension. That's step 3 of the plan,
left for a later decision.
