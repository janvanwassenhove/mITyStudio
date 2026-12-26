# Use your own AI subscription (MCP)

mITyStudio can be driven by the AI app you already pay for. The AI app calls
the studio's tools, so there is no API key and no per-provider model setup.

| Subscription | App to use |
|---|---|
| Claude | Claude desktop app or Claude Code |
| ChatGPT | ChatGPT desktop app or Codex |
| Google AI | Antigravity |

## Connect

From the repository root, on Windows:

```powershell
apps\studio-api\.venv\Scripts\python -m pip install -r apps\studio-api\requirements-core.txt
cd apps\studio-api
.venv\Scripts\python -m app.mcp_server --print-config
```

On macOS or Linux use `.venv/bin/python`. The last command prints the exact
settings for each app, with the right paths for your machine. Paste them in
and restart the app.

The songs come from `MITY_ROOT`. If you use the installed desktop app, set
`MITY_ROOT` to the workspace folder you chose there before running
`--print-config`; otherwise you get the repository's own projects.

Then ask, for example: *"Create a ska-punk song in mITyStudio about Monday
mornings, with horns, and export it as WAV."*

## Tools

| Tool | Does |
|---|---|
| `get_studio_guide` | every operation and the composing rules |
| `list_projects`, `create_project`, `get_project`, `get_track_notes` | find and read songs |
| `search_assets` | instruments, samples, scores and voices that fit |
| `apply_operations` | change the song |
| `undo_last_change` | go back one `apply_operations` call |
| `start_export`, `check_export` | render to WAV or MP3 |

There is no tool to delete a project, change settings or read API keys.

## How it works

- `app/mcp_server.py` is a separate process that the AI app starts over stdio.
  It works on the same files as the studio, which may be open or closed.
- Operations pass the same validation as the in-app chat
  (`services/operation_session.py`).
- An open studio window picks up changes within about 3 seconds, and Ctrl+Z
  undoes them. New songs appear in the project list within 10 seconds. If the studio tries to save an outdated copy, the backend
  answers 409 and the window loads the newer version. An edit you were making
  at that exact moment is dropped.

## Provider rules

Checked December 2026; these change often. Each user connects their own AI
app under their own login. Do not copy subscription login tokens into
mITyStudio, and do not run a vendor's command-line tool as a hidden model
backend for other users: use an API key for that
([llm-providers.md](llm-providers.md)).
