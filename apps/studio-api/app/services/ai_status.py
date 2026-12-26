"""Which AI answers, and how it is paid for.

"Connected" means two unrelated things in this app: an outside AI app may
drive the studio over MCP (ai_connect.py), and the built-in chat may use some
provider (llm/). Users could not tell which one was in use, or whether a paid
API key was involved. Everything the UI says about that comes from here.
No network calls: this is polled.
"""
from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from .llm import settings as llm_settings
from .llm.settings import LlmSettings

# how a request is paid for
PLAN, API, LOCAL, NONE = "plan", "api", "local", "none"

_NAMES = {"chatgpt": "ChatGPT", "claude_code": "Claude",
          "anthropic": "Claude", "openai": "OpenAI"}


def _host(base_url: str) -> str:
    try:
        return urlsplit(base_url.strip()).hostname or ""
    except ValueError:
        return ""


def _is_local(host: str) -> bool:
    """This computer or the home network: a model that runs there is free."""
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return bool(host) and ("." not in host or host.endswith(
            (".local", ".lan", ".home.arpa", ".internal")))


def billing(s: LlmSettings) -> str:
    if s.provider in ("chatgpt", "claude_code"):
        return PLAN
    if s.provider == "custom":
        return LOCAL if _is_local(_host(s.base_url)) else API
    return API if s.provider in ("anthropic", "openai") else NONE


def _problem(s: LlmSettings) -> str:
    """Why this provider cannot answer, as a code the UI explains; '' = ok."""
    if s.provider == "chatgpt":
        from .llm import chatgpt_login
        if not chatgpt_login.status()["signed_in"]:
            return "sign_in"
    elif s.provider == "claude_code":
        from .llm.subscription import claude_exe
        if not llm_settings.claude_code_enabled():
            return "not_enabled"
        if claude_exe() is None:
            return "missing_program"
    elif s.provider == "custom":
        if not s.base_url.strip():
            return "no_url"
        # an unknown server may well work without a key; known services do not
        if llm_settings.needs_key(s.base_url) \
                and not llm_settings.api_key_is_set("custom"):
            return "no_key"
    elif s.provider in ("anthropic", "openai"):
        if not llm_settings.api_key_is_set(s.provider):
            return "no_key"
    if s.provider != "mock" and not s.model.strip():
        return "no_model"
    return ""


def chat_route(s: LlmSettings | None = None) -> dict:
    s = s or llm_settings.load_settings()
    problem = _problem(s)
    return {"provider": s.provider,
            "name": _NAMES.get(s.provider) or _host(s.base_url),
            "model": "" if s.provider == "mock" else s.model,
            "billing": billing(s), "ready": not problem, "problem": problem}


def photo_route() -> dict:
    """Reading a photo of a score never goes through a subscription: it needs
    a vision API key, and picks up one from the environment by itself."""
    from .score_vision import vision_service
    name = vision_service()
    return {"name": name or "", "billing": API if name else NONE,
            "ready": name is not None,
            "problem": "" if name else "no_key"}


def _voice_checks() -> list[dict]:
    from . import face_id, voice_profiles
    from .capabilities import detect_capabilities
    from .rvc_convert import rvc_available, training_status
    from .svs_engine import svs_status

    caps = detect_capabilities()
    svs = svs_status()
    banks = len(svs["banks"])
    profiles = voice_profiles.list_profiles()
    trained = sum(1 for p in profiles if training_status(p).get("ready"))
    face = face_id.status()
    return [
        {"id": "singing", "count": banks,
         "ok": bool(svs["runtime_available"] and svs["vocoder_installed"]
                    and banks)},
        {"id": "voice_clone", "count": len(profiles),
         "ok": bool(caps.get("voice_clone"))},
        {"id": "voice_training", "count": trained, "ok": rvc_available()},
        {"id": "face", "count": sum(1 for p in profiles if p.face_enrolled),
         "ok": bool(face["available"])},
        {"id": "instruments", "count": 0, "ok": bool(caps.get("fluidsynth"))},
        {"id": "export", "count": 0, "ok": bool(caps.get("ffmpeg"))},
    ]


def checks() -> list[dict]:
    """Every AI-related part of the studio, one line each. One broken part
    must not hide the others."""
    from . import ai_connect
    try:
        out = _voice_checks()
    except Exception as e:  # noqa: BLE001 — shown to the user
        out = [{"id": "voice", "ok": False, "count": 0, "error": str(e)[:200]}]
    apps = [a["name"] for a in ai_connect.status() if a["connected"]]
    out.append({"id": "outside_apps", "ok": bool(apps), "count": len(apps),
                "names": apps, "optional": True})
    return out
