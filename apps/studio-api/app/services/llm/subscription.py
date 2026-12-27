"""Providers for the in-app chat that use a subscription, not an API key.

- ChatGptPlanProvider: Sign in with ChatGPT (see chatgpt_login.py).
- ClaudeCodeProvider: PRIVATE USE ONLY. Runs the user's own, unmodified
  Claude Code. Anthropic does not allow offering Claude plan usage in an app
  for others without approval, so it is off unless the owner of this computer
  puts `"claude_code_personal": true` in local_settings.json (git-ignored).
  Do not enable it in a release.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx

from . import chatgpt_login
from .provider import LlmProvider, LlmProviderError, _extract_json
from .settings import LlmSettings, claude_code_enabled

RESPONSES_URL = f"{chatgpt_login.RESOURCE}/responses"
JSON_ONLY = ("Reply with ONLY the JSON object described earlier (a 'reply' "
             "string and an 'operations' array). No prose.")

_MESSAGES = {
    "subscription_sharing_usage_limit_exceeded":
        "ChatGPT plan limit reached",
    "subscription_sharing_user_not_eligible":
        "this ChatGPT account or workspace cannot use its plan in other apps",
    "subscription_sharing_usage_unavailable":
        "ChatGPT could not check your plan usage; try again in a moment",
    "subscription_sharing_user_unavailable":
        "ChatGPT is temporarily unavailable; try again in a moment",
}


class _PlanProvider(LlmProvider):
    """Shared: ask once, and once more when the answer was not JSON."""

    settings: LlmSettings

    def _ask(self, system_prompt: str, turns: list[dict]) -> tuple[str, int, int]:
        raise NotImplementedError

    def plan(self, system_prompt: str, user_message: str) -> dict:
        turns = [{"role": "user", "content": user_message}]
        text, in_tok, out_tok = self._ask(system_prompt, turns)
        try:
            data = _extract_json(text)
        except LlmProviderError:
            turns += [{"role": "assistant", "content": text[:1500] or "(empty)"},
                      {"role": "user", "content": JSON_ONLY}]
            text2, i2, o2 = self._ask(system_prompt, turns)
            in_tok, out_tok = in_tok + i2, out_tok + o2
            try:
                data = _extract_json(text2)
            except LlmProviderError:
                prose = (text2 or text).strip()
                if not prose:
                    raise
                data = {"reply": prose[:800], "operations": []}
        self.last_usage = {"model": self.settings.model,
                           "input_tokens": in_tok, "output_tokens": out_tok}
        return data

    def _model(self) -> str:
        if not self.settings.model.strip():
            raise LlmProviderError("choose a model first")
        return self.settings.model.strip()


# --- ChatGPT ----------------------------------------------------------------

def _token() -> str:
    try:
        return chatgpt_login.access_token()
    except chatgpt_login.LoginError as e:
        raise LlmProviderError(str(e)) from e


def _raise_api_error(status: int, body) -> None:
    err = body.get("error") if isinstance(body, dict) else None
    code = str((err or {}).get("code") or "") if isinstance(err, dict) else ""
    detail = _MESSAGES.get(code) or code or (
        str(body.get("detail", "")) if isinstance(body, dict) else "")
    raise LlmProviderError(f"ChatGPT: {detail or 'request failed'} "
                           f"(HTTP {status})"[:300])


def chatgpt_models() -> list[str]:
    r = httpx.get(f"{chatgpt_login.RESOURCE}/models", timeout=20,
                  headers={"Authorization": f"Bearer {_token()}"})
    if r.status_code != 200:
        try:
            _raise_api_error(r.status_code, r.json())
        except ValueError:
            _raise_api_error(r.status_code, {})
    return [m["slug"] for m in r.json().get("models", [])
            if m.get("visibility") == "list" and m.get("slug")]


class ChatGptPlanProvider(_PlanProvider):
    def __init__(self, settings: LlmSettings) -> None:
        self.settings = settings

    def look(self, instructions, question, images):
        content: list[dict] = [{"type": "input_text", "text": question}]
        content += [{"type": "input_image", "detail": "high", "image_url":
                     "data:image/png;base64," + base64.b64encode(i).decode()}
                    for i in images]
        # reading notes well takes some thought
        return self._ask(instructions, [{"role": "user", "content": content}],
                         effort="high")[0]

    def _ask(self, system_prompt, turns, effort=""):
        # the preview rejects temperature and output limits, and requires
        # store=false with streaming
        body = {"model": self._model(), "instructions": system_prompt,
                "input": turns, "store": False, "stream": True}
        if effort:
            body["reasoning"] = {"effort": effort}
        parts: list[str] = []
        try:
            with httpx.stream(
                    "POST", RESPONSES_URL, json=body,
                    timeout=httpx.Timeout(30, read=300),
                    headers={"Authorization": f"Bearer {_token()}"}) as r:
                if r.status_code != 200:
                    r.read()
                    try:
                        payload = r.json()
                    except ValueError:
                        payload = {}
                    _raise_api_error(r.status_code, payload)
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    event = json.loads(raw)
                    kind = event.get("type")
                    if kind == "response.output_text.delta":
                        parts.append(event.get("delta", ""))
                    elif kind == "response.completed":
                        usage = event.get("response", {}).get("usage") or {}
                        return ("".join(parts), usage.get("input_tokens", 0) or 0,
                                usage.get("output_tokens", 0) or 0)
                    elif kind == "response.failed":
                        _raise_api_error(200, event.get("response", {}))
                    elif kind == "error":
                        _raise_api_error(200, event if event.get("error")
                                         else {"error": event})
                    elif kind == "response.incomplete":
                        raise LlmProviderError("ChatGPT stopped before the "
                                               "answer was complete")
        except (httpx.HTTPError, json.JSONDecodeError) as e:
            raise LlmProviderError(
                f"ChatGPT could not be reached ({type(e).__name__})") from e
        raise LlmProviderError("ChatGPT stopped before the answer was complete")

    def test_connection(self) -> tuple[bool, str]:
        try:
            self._ask("Reply with OK.", [{"role": "user", "content": "OK?"}])
            return True, f"connected through your ChatGPT plan ({self._model()})"
        except LlmProviderError as e:
            return False, str(e)


# --- Claude Code (private use) ----------------------------------------------

CLAUDE_MODELS = ["sonnet", "opus", "haiku"]      # always the latest version


def _claude_env() -> dict:
    """Without API credentials, so usage can never be billed per token."""
    drop = ("ANTHROPIC_", "CLAUDE_CODE_USE_", "CLAUDECODE")
    return {k: v for k, v in os.environ.items()
            if not k.upper().startswith(drop) and k.upper() != "CLAUDE_API_KEY"}


def claude_exe() -> str | None:
    """The user's own Claude Code. An app started from the Start menu can
    have an older PATH than a terminal, so the installer's own folder is
    checked too."""
    found = shutil.which("claude")
    if found:
        return found
    name = "claude.exe" if sys.platform == "win32" else "claude"
    path = Path.home() / ".local" / "bin" / name
    return str(path) if path.is_file() else None


def _run_claude(args: list[str], stdin: str, cwd: str, timeout: int):
    exe = claude_exe()
    if exe is None:
        raise LlmProviderError("Claude Code was not found on this computer")
    try:
        return subprocess.run(
            [exe, *args], input=stdin, capture_output=True, encoding="utf-8",
            errors="replace", timeout=timeout, cwd=cwd, env=_claude_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if sys.platform == "win32" else 0)
    except subprocess.TimeoutExpired as e:
        raise LlmProviderError("Claude Code took too long to answer") from e
    except OSError as e:
        raise LlmProviderError(f"Claude Code could not start: {e}") from e


def _require_claude_plan(cwd: str) -> None:
    r = _run_claude(["auth", "status"], "", cwd, 30)
    try:
        info = json.loads(r.stdout)
    except json.JSONDecodeError:
        info = {}
    if not info.get("loggedIn"):
        raise LlmProviderError("sign in to Claude Code first: open a terminal, "
                               "type claude, then /login")
    method = str(info.get("authMethod", "")).lower()
    if "api" in method or "console" in method or "helper" in method:
        raise LlmProviderError(
            "Claude Code uses an API key here, not your subscription; "
            "sign in again with /login and choose your Claude account")


class ClaudeCodeProvider(_PlanProvider):
    def __init__(self, settings: LlmSettings) -> None:
        self.settings = settings

    def _ask(self, system_prompt, turns):
        if not claude_code_enabled():
            raise LlmProviderError("Claude Code is not enabled on this computer")
        prompt = turns[0]["content"] if len(turns) == 1 else "\n\n".join(
            f"[{t['role']}]\n{t['content']}" for t in turns)
        with tempfile.TemporaryDirectory(prefix="mity-claude-") as cwd:
            _require_claude_plan(cwd)
            # a file, because Windows cuts off long command lines
            system = Path(cwd) / "system.txt"
            system.write_text(system_prompt, encoding="utf-8")
            r = _run_claude(
                ["-p", "--model", self._model(), "--output-format", "json",
                 "--system-prompt-file", str(system),
                 # text in, text out: no tools, plugins, hooks or saved chats
                 "--tools", "", "--safe-mode", "--strict-mcp-config",
                 "--no-session-persistence"], prompt, cwd, 300)
        try:
            out = json.loads(r.stdout)
        except json.JSONDecodeError as e:
            raise LlmProviderError("Claude Code: " + (
                (r.stderr or r.stdout).strip()[-300:] or "no answer")) from e
        if out.get("is_error") or r.returncode != 0:
            raise LlmProviderError(
                f"Claude Code: {str(out.get('result') or 'request failed')[:300]}")
        usage = out.get("usage") or {}
        tokens_in = sum(usage.get(k) or 0 for k in (
            "input_tokens", "cache_creation_input_tokens",
            "cache_read_input_tokens"))
        return str(out.get("result") or ""), tokens_in, \
            usage.get("output_tokens") or 0

    def test_connection(self) -> tuple[bool, str]:
        try:
            self._ask("Reply with OK.", [{"role": "user", "content": "OK?"}])
            return True, f"connected through your Claude plan ({self._model()})"
        except LlmProviderError as e:
            return False, str(e)
