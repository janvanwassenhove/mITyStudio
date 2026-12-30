from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..models.effect_params import EFFECT_PARAMS
from ..services import ai_connect, ai_status
from ..services.llm import settings as llm_settings
from ..services.llm.provider import get_provider
from ..services.llm import chatgpt_login
from ..services.llm.settings import KEY_PROVIDERS, LlmSettings

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("/ai-apps")
def get_ai_apps() -> list[dict]:
    """The user's own AI apps on this computer and whether they are connected
    to this studio over MCP (docs/mcp.md)."""
    return ai_connect.status()


@router.get("/ai-status")
def get_ai_status() -> dict:
    """Who answers the built-in chat and how it is paid for."""
    return {"chat": ai_status.chat_route(), "photo": ai_status.photo_route()}


@router.get("/ai-checks")
def get_ai_checks() -> list[dict]:
    return ai_status.checks()


class AiAppUpdate(BaseModel):
    connected: bool


@router.put("/ai-apps/{app_id}")
def put_ai_app(app_id: str, update: AiAppUpdate) -> list[dict]:
    try:
        ai_connect.set_connection(app_id, update.connected)
    except ai_connect.ConnectError as e:
        raise HTTPException(409, str(e))
    return ai_connect.status()


@router.get("/chatgpt")
def get_chatgpt() -> dict:
    """Sign-in state only; tokens never leave the backend."""
    return chatgpt_login.status()


class ChatGptLogin(BaseModel):
    new_account: bool = False


@router.post("/chatgpt/login")
def post_chatgpt_login(req: ChatGptLogin) -> dict:
    return chatgpt_login.start_login(req.new_account)


@router.post("/chatgpt/logout")
def post_chatgpt_logout() -> dict:
    return chatgpt_login.sign_out()


class LlmSettingsUpdate(BaseModel):
    provider: str = "mock"
    model: str = ""
    base_url: str = ""
    temperature: float = Field(default=0.4, ge=0.0, le=1.0)
    max_tokens: int = Field(default=4096, ge=256, le=64000)
    api_key: str | None = None   # write-only; stored per provider; "" clears


def _public(s: LlmSettings) -> dict:
    return {"provider": s.provider, "model": s.model, "base_url": s.base_url,
            "temperature": s.temperature, "max_tokens": s.max_tokens,
            "providers": list(llm_settings.available_providers()),
            "api_keys_set": llm_settings.api_keys_set(s.base_url),
            "api_key_sources": llm_settings.api_key_sources(s.base_url),
            "api_key_set": llm_settings.api_key_is_set(s.provider)}


@router.get("/llm")
def get_llm_settings() -> dict:
    return _public(llm_settings.load_settings())


@router.put("/llm")
def put_llm_settings(update: LlmSettingsUpdate) -> dict:
    known = llm_settings.available_providers()
    if update.provider not in known:
        raise HTTPException(422, f"unknown provider {update.provider!r} "
                                 f"(available: {', '.join(known)})")
    model = update.model.strip() or llm_settings.default_model(update.provider)
    s = LlmSettings(provider=update.provider, model=model,
                    base_url=update.base_url.strip(),
                    temperature=update.temperature,
                    max_tokens=update.max_tokens)
    llm_settings.save_settings(s)
    if update.api_key is not None and update.provider in KEY_PROVIDERS:
        llm_settings.store_api_key(update.provider, update.api_key.strip())
    return _public(s)


@router.post("/llm/test")
def test_llm() -> dict:
    s = llm_settings.load_settings()
    ok, message = get_provider(s).test_connection()
    return {"ok": ok, "message": message}


_FALLBACK_MODELS = {
    "anthropic": ["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5",
                  "claude-fable-5-2", "claude-sonnet-5"],
    "openai": ["gpt-5.2", "gpt-5.2-mini", "gpt-4.1", "gpt-4o", "gpt-4o-mini"],
    "custom": [],
}


@router.get("/llm/models")
def list_models(provider: str, base_url: str = "") -> dict:
    """Models for a provider: fetched live from the provider's models API
    when a key is available, curated fallback otherwise."""
    if provider not in llm_settings.available_providers():
        raise HTTPException(422, f"unknown provider {provider!r}")
    if provider in ("chatgpt", "claude_code"):
        from ..services.llm import subscription
        if provider == "claude_code":
            return {"models": subscription.CLAUDE_MODELS, "source": "static"}
        if not chatgpt_login.status()["signed_in"]:
            return {"models": [], "source": "fallback"}
        try:
            return {"models": subscription.chatgpt_models(), "source": "live"}
        except Exception as e:  # noqa: BLE001 — shown as an empty list
            return {"models": [], "source": "fallback", "error": str(e)[:200]}
    if provider == "mock":
        return {"models": ["mock"], "source": "static"}

    key = llm_settings.get_api_key(provider, base_url)
    fallback = {"models": _FALLBACK_MODELS.get(provider, []),
                "source": "fallback"}
    if not key and not (provider == "custom" and base_url):
        return fallback
    try:
        if provider == "anthropic":
            import anthropic
            client = anthropic.Anthropic(api_key=key)
            models = [m.id for m in client.models.list(limit=50)]
        else:
            from openai import OpenAI
            client = OpenAI(api_key=key or "not-needed",
                            base_url=base_url.strip() or None, timeout=15)
            models = [m.id for m in client.models.list()]
        if not models:
            return fallback
        # chat-capable first: filter obvious non-chat artifacts for openai
        if provider == "openai":
            models = [m for m in models
                      if not any(x in m for x in ("embedding", "whisper",
                                                  "tts", "dall-e", "audio",
                                                  "image", "moderation",
                                                  "realtime", "transcribe"))]
        return {"models": sorted(models), "source": "live"}
    except Exception as e:
        fallback["error"] = str(e)[:200]
        return fallback


@router.get("/vocal-options")
def vocal_options(style: str = "", bpm: float = 120) -> dict:
    """Ways of singing and ready-made vocal sounds, and which ones belong to
    a song in this style."""
    from ..models.song import SongProject, Track
    from ..services import vocal_sounds
    from ..services.singer.styles import LOUD, STYLES, style_of
    song = SongProject(title="", style=style, bpm=min(max(bpm, 20), 300))
    fits = {genre: vocal_sounds.fitting_sound(song, Track(
        name="", track_type="lead_vocal", vocal_genre=genre))
        for genre in ("", *STYLES)}
    return {"styles": list(STYLES), "suggested_style": style_of(style),
            "loud_styles": LOUD,
            "sound_for_style": fits,
            "sounds": {name: [e.model_dump(exclude={"id"}) for e in
                              vocal_sounds.effects_of(song, name)]
                       for name in vocal_sounds.SOUNDS}}


@router.get("/effect-params")
def effect_params() -> dict:
    """Per effect the settings it has, each [default, lowest, highest]."""
    return EFFECT_PARAMS
