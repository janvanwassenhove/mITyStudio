"""The user must always know which AI answers, how it is paid for, and when
it did not answer at all."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tests.test_projects import make_project
from tests.test_song_pipeline import _wait_done

KEY_VARS = ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "OPENAI_API_KEY",
            "MITY_LLM_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for name in KEY_VARS:
        monkeypatch.delenv(name, raising=False)


def _use(client, **kw):
    r = client.put("/api/settings/llm", json=kw)
    assert r.status_code == 200, r.text


def _chat_route(client) -> dict:
    return client.get("/api/settings/ai-status").json()["chat"]


def test_each_route_says_how_it_is_paid_for(client, workspace, monkeypatch):
    assert _chat_route(client)["billing"] == "none"

    _use(client, provider="openai", model="gpt-x")
    assert _chat_route(client) == {
        "provider": "openai", "name": "OpenAI", "model": "gpt-x",
        "billing": "api", "ready": False, "problem": "no_key"}
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert _chat_route(client)["ready"]

    _use(client, provider="chatgpt", model="gpt-x")
    s = _chat_route(client)       # an API key present must not change this
    assert (s["billing"], s["problem"]) == ("plan", "sign_in")

    _use(client, provider="custom", model="m", base_url="http://localhost:11434/v1")
    assert _chat_route(client)["billing"] == "local"
    _use(client, provider="custom", model="m", base_url="https://openrouter.ai/api/v1")
    s = _chat_route(client)
    assert (s["billing"], s["name"]) == ("api", "openrouter.ai")


@pytest.mark.parametrize("url, billing, problem", [
    ("http://192.168.1.20:11434/v1", "local", ""),     # a model at home
    ("http://nas:11434/v1", "local", ""),
    ("https://llm.example.org/v1", "api", ""),         # may be keyless
    ("https://api.groq.com/openai/v1", "api", "no_key"),
])
def test_own_ai_servers_work_without_a_key(client, monkeypatch, url, billing, problem):
    for env in ("GROQ_API_KEY", "MITY_LLM_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    _use(client, provider="custom", model="m", base_url=url)
    chat = client.get("/api/settings/ai-status").json()["chat"]
    assert (chat["billing"], chat["problem"]) == (billing, problem)


def test_claude_plan_without_the_program_is_reported(client, workspace, monkeypatch):
    workspace.local_settings_path.write_text(
        json.dumps({"claude_code_personal": True}), encoding="utf-8")
    from app.services.llm import subscription
    monkeypatch.setattr(subscription, "claude_exe", lambda: None)
    _use(client, provider="claude_code", model="sonnet")
    s = _chat_route(client)
    assert (s["name"], s["billing"], s["problem"]) == ("Claude", "plan", "missing_program")

    p = make_project(client)
    u = client.post(f"/api/projects/{p['id']}/chat",
                    json={"message": "make it faster"}).json()["usage"]
    assert (u["error_kind"], u["via"], u["billing"]) == ("setup", "Claude", "plan")


def test_song_generation_stops_when_the_ai_does_not_answer(client, workspace):
    """It used to go on with stock patterns and report success."""
    _use(client, provider="openai", model="gpt-x")
    p = make_project(client)
    r = client.post(f"/api/projects/{p['id']}/generate-song",
                    json={"prompt": "a pop song"})
    job = _wait_done(client, p["id"], r.json()["job_id"])
    assert (job["status"], job["error_kind"]) == ("error", "setup")
    assert client.get(f"/api/projects/{p['id']}").json()["tracks"] == []


def test_photo_reading_names_the_paid_service(client, workspace, monkeypatch):
    photo = client.get("/api/settings/ai-status").json()["photo"]
    assert (photo["ready"], photo["billing"]) == (False, "none")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    photo = client.get("/api/settings/ai-status").json()["photo"]
    assert (photo["name"], photo["billing"]) == ("Google Gemini", "api")


def test_checks_cover_every_ai_part(client, workspace):
    ids = {c["id"] for c in client.get("/api/settings/ai-checks").json()}
    assert ids == {"singing", "voice_clone", "voice_training", "face",
                   "instruments", "export", "outside_apps"}


@pytest.mark.parametrize("message,kind", [
    ("LLM request failed: Connection error.", "offline"),
    ("no API key configured (Settings)", "setup"),
    ("Error code: 401 - invalid x-api-key", "auth"),
])
def test_error_kinds(message, kind):
    from app.services.llm.provider import classify_llm_error
    assert classify_llm_error(message) == kind


def test_anthropic_request_fits_current_models(monkeypatch):
    """temperature is refused by current Claude models; the connection test
    did not send it, so it passed while every chat message failed."""
    from app.services.llm.provider import AnthropicProvider, LlmProviderError
    from app.services.llm.settings import LlmSettings
    sent: dict = {}
    answer = SimpleNamespace(
        stop_reason="end_turn", usage=None,
        content=[SimpleNamespace(type="thinking", thinking=""),
                 SimpleNamespace(type="text", text='{"reply": "ok"}')])

    class Stream:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get_final_message(self): return answer

    def stream(**kw):
        sent.update(kw)
        return Stream()

    provider = AnthropicProvider(LlmSettings(provider="anthropic"))
    monkeypatch.setattr(provider, "_client", lambda: SimpleNamespace(
        messages=SimpleNamespace(stream=stream)))
    assert provider.plan("s", "u")["reply"] == "ok"
    assert "temperature" not in sent and sent["max_tokens"] >= 16000
    answer.stop_reason = "refusal"
    with pytest.raises(LlmProviderError, match="declined"):
        provider.plan("s", "u")
