# Use your own AI subscription (MCP)

mITyStudio can be driven by the AI app you already pay for. The AI app calls
the studio's tools, so there is no API key and no per-provider model setup.

| Subscription | App to use |
|---|---|
| Claude | Claude desktop app or Claude Code (also inside VS Code) |
| ChatGPT | ChatGPT desktop app or Codex |
| Google AI | Antigravity |

## Connect

Open mITyStudio, go to **Settings**, and press **Connect** next to your AI
app. Quit that app completely, start it again, and it is ready. Pressing
Connect in the installed desktop app uses its own song folder; pressing it in
a development copy uses that copy's songs.

The button adds one `mitystudio` entry to the AI app's own settings file and
keeps a backup next to it (`*.mitystudio-backup`). Disconnect removes the
entry. Claude for Windows moved its settings to
`%LOCALAPPDATA%\Claude-Data` in November 2026; a connection made before that
shows as not connected, and pressing Connect again repairs it. To do it by hand, run this in `apps/studio-api` with the backend's
Python: `python -m app.mcp_server --print-config`.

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

`get_project` gives the whole song in words (`services/song_view.py`): sections
with chords, every track with its sound, volume, pan, effects and settings,
singer, samples, lyrics and the mix. Notes are only counted; `get_track_notes`
gives them. The in-app chat gets the same view, the last eight messages of the
conversation, and may look up notes or search the library before it answers
(`services/operation_planner.py`). Neither can hear audio.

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
app under their own login. To chat inside mITyStudio itself with a
subscription, see [llm-providers.md](llm-providers.md).
