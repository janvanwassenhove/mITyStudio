# LLM providers

The chat panel plans song changes through an `LlmProvider`. Every provider
returns the same JSON operation format; the backend validates every operation
against the asset registry before applying — no provider can invent assets or
touch files/audio directly.

## Available providers

| Provider | Models | Key | Notes |
|---|---|---|---|
| `mock` | — | none | deterministic keyword planner; default, always works |
| `chatgpt` | the models of your ChatGPT plan | none, sign in | your own ChatGPT plan, see below |
| `claude_code` | `sonnet`, `opus`, `haiku` | none | private use only, off by default, see below |
| `anthropic` | Claude (e.g. `claude-sonnet-5`) | Settings or `ANTHROPIC_API_KEY` | official `anthropic` SDK |
| `openai` | GPT (e.g. `gpt-5.2`) | Settings or `OPENAI_API_KEY` | official `openai` SDK |
| `custom` | anything | Settings or `MITY_LLM_API_KEY`; optional for local servers | **any OpenAI-compatible endpoint** via base URL |

### Custom / bring-your-own-provider examples

Set provider to *Custom*, then:

| Service | Base URL | Model example |
|---|---|---|
| OpenRouter | `https://openrouter.ai/api/v1` | `anthropic/claude-sonnet-5` |
| Groq | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| Mistral | `https://api.mistral.ai/v1` | `mistral-large-latest` |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| Ollama (local) | `http://localhost:11434/v1` | `llama3.1` (no key needed) |
| LM Studio (local) | `http://localhost:1234/v1` | as configured (no key needed) |

The custom provider sends `response_format: json_object` when the server
supports it and falls back gracefully when it doesn't.

## Your own subscription in the built-in chat

**ChatGPT.** Choose *ChatGPT* and press *Continue with ChatGPT*. You sign in on
OpenAI's page; requests then count toward your plan. The login is kept in your
user profile (`%LOCALAPPDATA%\mITyStudio\chatgpt-login.json` on Windows,
`~/.config/mitystudio/` elsewhere), readable by your own account but not
encrypted. This uses OpenAI's
[Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source)
preview, which is meant for open-source and locally run apps. A paid or hosted
version needs OpenAI's approval.

**Claude Code.** Runs your own installed Claude Code without tools or API keys.
Anthropic [does not allow](https://code.claude.com/docs/en/legal-and-compliance)
apps to offer Claude plan usage to others without approval, so this is only
for the owner of the computer and must stay off in releases. To turn it on for
yourself, add `"claude_code_personal": true` to `local_settings.json`.

**Photos and PDFs of sheet music** are read by the AI you chose for the chat,
or by your ChatGPT plan when you are signed in; an API key is only used when
there is neither. See [assets.md](assets.md).

## Which AI is answering?

The badge above the chat and on the start screen names the AI that will answer
and what it costs you: your subscription, a paid API key, or nothing (this
computer). Every answer repeats it. A subscription never falls back to an API
key: if it cannot answer, the chat says so and nothing is charged.

This is separate from connecting the Claude or ChatGPT *app* to the studio, see
[mcp.md](mcp.md): there you chat in that app, and it changes your song here.

## Key storage & environment variables

Key lookup order (per provider): **stored key → environment variables**.

- Stored keys live **per provider** in `local_settings.json` at the workspace
  root (git-ignored). Switching providers keeps other keys intact; saving an
  empty key clears that provider's stored key.
- Provider env vars: `ANTHROPIC_API_KEY` / `CLAUDE_API_KEY` (anthropic),
  `OPENAI_API_KEY` (openai), `MITY_LLM_API_KEY` (generic fallback for all).
- The **custom** provider also auto-detects the conventional env var for the
  service its base URL points at: `OPENROUTER_API_KEY`, `GROQ_API_KEY`,
  `MISTRAL_API_KEY`, `DEEPSEEK_API_KEY`, `TOGETHER_API_KEY`,
  `GEMINI_API_KEY` (googleapis URLs), `CEREBRAS_API_KEY`, `XAI_API_KEY`,
  `PERPLEXITY_API_KEY`, `FIREWORKS_API_KEY`. Point the base URL at
  OpenRouter and your existing `OPENROUTER_API_KEY` just works — no
  copy-pasting keys.
- The API never returns key values — `GET /api/settings/llm` reports
  `api_keys_set` (booleans) and `api_key_sources` (`"stored"` or the env var
  name), which the Settings UI displays per provider.

## Endpoints

- `GET /api/settings/llm` — settings + provider list + key status
- `PUT /api/settings/llm` — save settings; `api_key` field is write-only
- `GET /api/settings/ai-status` — which AI answers, how it is paid, what is missing
- `GET /api/settings/effect-params` — every effect with its settings and ranges
- `POST /api/settings/llm/test` — live connection test for the active provider

## Guarantees (tested)

- Providers returning invented asset ids get those operations rejected;
  valid operations in the same batch still apply.
- Unknown operation types are rejected at validation.
- Missing keys / missing base URL fail with a clear message, never a crash.
- The mock provider keeps the whole studio functional with zero configuration.
