import io, os
os.environ["CONSOLE_KEY"] = "k"; 
import pytest
from fastapi.testclient import TestClient
from app import config, db, fnol, main, voice
main.CONSOLE_KEY = "k"
H = {"X-Console-Key": "k"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path); monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db"); db.init_db(); main._starts.clear()
    return TestClient(main.app)


def test_console_needs_key(api):
    i = api.post("/api/calls").json()["call_id"]
    for u in ["/api/console", f"/api/console/{i}", "/api/console/photo/1"]: assert api.get(u).status_code == 401
    assert api.post("/api/console/claims/x/decide", json={"decision": "REJECT", "reviewer": "a", "reason": "b"}).status_code == 401
    assert api.get("/api/console", headers=H).status_code == 200


def test_bad_inputs(api):
    i = api.post("/api/calls").json()["call_id"]
    assert api.get("/api/calls/nope").status_code == 404
    assert api.post(f"/api/calls/{i}/photos", data={"kind": "../x"}, files={"file": b"x"}).status_code == 400
    assert api.post(f"/api/calls/{i}/photos", data={"kind": "plate"}, files={"file": b"x"}).status_code == 400


def test_voice_not_configured_is_honest(api, monkeypatch):
    monkeypatch.setattr(config, "PROJECT", ""); i = api.post("/api/calls").json()["call_id"]
    with api.websocket_connect(f"/ws/{i}") as w: assert w.receive_json()["code"] == "not_configured"


def test_agent_builds_with_all_tools(api):
    async def n(*a): pass
    a = voice.make_agent(voice.make_tools(fnol.start(), n)); assert len(a.tools) == 12 and a.model == config.LIVE_MODEL


def test_transcript_turns(api):
    i = fnol.start(); t = voice.Transcript(i)
    t.user("ha", False); t.user("an", False); t.user("haan", True); s = fnol.load(i)["state"]; assert (s["user_turn"], s["last_user_text"]) == (1, "haan")
    t.user("nahi", False); assert fnol.load(i)["state"]["user_turn"] == 2


def test_rate_limit(api):
    assert [api.post("/api/calls").status_code for _ in range(31)][-1] == 429


def test_fake_live_session(api, monkeypatch):
    """Drives the real WebSocket loop with a stand-in for Gemini: audio, interruption and turn end reach the phone."""
    from google.adk.events import Event
    from google.genai import types
    monkeypatch.setattr(config, "PROJECT", "p")
    class R:
        def __init__(self, **k): pass
        async def run_live(self, **k):
            T = types.Transcription
            yield Event(author="user", input_transcription=T(text="chot nahi", finished=True))
            yield Event(author="bima_mitra", content=types.Content(parts=[types.Part(inline_data=types.Blob(mime_type="audio/pcm", data=b"\1\2"))]))
            yield Event(author="bima_mitra", interrupted=True); yield Event(author="bima_mitra", turn_complete=True)
    monkeypatch.setattr(voice, "Runner", R); i = api.post("/api/calls").json()["call_id"]
    with api.websocket_connect(f"/ws/{i}") as w:
        assert w.receive_json()["text"] == "chot nahi"; assert w.receive_bytes() == b"\1\2"
        assert w.receive_json()["type"] == "interrupted"; assert w.receive_json()["type"] == "turn_complete"
    assert "customer" in [e["kind"] for e in fnol.events(i)] and i not in voice.QUEUES
