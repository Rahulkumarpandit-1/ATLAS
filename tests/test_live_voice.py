"""Tests for opt-in Gemini 4 Live streaming voice session & API endpoints."""

from __future__ import annotations

import asyncio
import base64
import json

from starlette.testclient import TestClient

from freefall.desktop import DesktopService, create_app
from freefall.desktop.live_voice import DEFAULT_LIVE_MODEL, GeminiLiveVoiceSession


class _FakeWS:
    def __init__(self, incoming: list[dict]):
        self._incoming = [json.dumps(m) for m in incoming]
        self.sent: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        pass

    async def send(self, data: str) -> None:
        self.sent.append(json.loads(data))

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if not self._incoming:
            raise StopAsyncIteration
        return self._incoming.pop(0)


def test_live_voice_setup_tool_call_approval_and_barge_in():
    events: list[tuple[str, str]] = []
    executed: list[str] = []
    approvals: list[bool] = []
    ws_ref: dict[str, _FakeWS] = {}

    incoming = [
        {"setupComplete": {}},
        {"serverContent": {"inputTranscription": {"text": "open chrome"}}},
        {
            "toolCall": {
                "functionCalls": [
                    {"id": "fc1", "name": "execute_desktop_command", "args": {"command": "open chrome"}},
                ]
            }
        },
        {"serverContent": {"outputTranscription": {"text": "Opened Chrome."}}},
        {
            "serverContent": {
                "modelTurn": {"parts": [{"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": base64.b64encode(b"\x01\x00" * 100).decode("ascii")}}]}
            }
        },
        {"serverContent": {"interrupted": True}},
        {"toolCall": {"functionCalls": [{"id": "fc2", "name": "answer_approval", "args": {"approved": True}}]}},
        {"serverContent": {"turnComplete": True}},
    ]

    async def fake_exec(cmd: str) -> dict:
        executed.append(cmd)
        return {"task": {"state": "COMPLETED"}, "reply": "Opened Google Chrome."}

    def fake_resolve(approved: bool) -> dict:
        approvals.append(approved)
        return {"approved": approved}

    def ws_factory():
        w = _FakeWS(list(incoming))
        ws_ref["ws"] = w
        return w

    async def scenario():
        session = GeminiLiveVoiceSession(
            api_key="dummy-gem",
            execute_command=fake_exec,
            resolve_approval=fake_resolve,
            on_state=lambda s, t: events.append((s, t)),
            play_audio=False,
        )
        # Seed audio buffer manually to verify barge-in clears queued audio immediately.
        session._player._enabled = True
        session._player.enqueue(b"\x02\x00" * 50)
        assert len(session._player._buf) == 100

        session._active = True
        session._in_queue = asyncio.Queue()
        async with ws_factory() as ws:
            session._active = True
            await session._handle_server_message(ws, json.dumps(incoming[0]))
            for m in incoming[1:]:
                await session._handle_server_message(ws, json.dumps(m))

        assert executed == ["open chrome"]
        assert approvals == [True]
        assert len(session._player._buf) == 0  # cleared on interrupted!
        assert any(s == "speech" and "open chrome" in t for s, t in events)
        assert any(s == "ok" and "Opened Chrome" in t for s, t in events)
        assert any(s == "listening" and "Interrupted" in t for s, t in events)
        tool_resps = [m for m in ws.sent if "toolResponse" in m]
        assert len(tool_resps) == 2
        assert tool_resps[0]["toolResponse"]["functionResponses"][0]["response"]["ok"] is True
        assert tool_resps[1]["toolResponse"]["functionResponses"][0]["response"]["ok"] is True

    asyncio.run(scenario())


def test_live_voice_endpoints_require_auth_and_key(tmp_path, monkeypatch):
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="off",
        tts_spec="off",
        use_credentials_vault=False,
    )
    app = create_app(svc, api_token="lv-tok")
    client = TestClient(app, base_url="http://127.0.0.1:8788")
    headers = {"X-Atlas-Token": "lv-tok"}
    try:
        assert client.post("/api/voice/live/start").status_code == 401
        assert client.post("/api/voice/live/stop").status_code == 401

        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        r = client.post("/api/voice/live/start", headers=headers)
        assert r.status_code == 400
        assert "GEMINI_API_KEY" in r.json()["error"]

        st = client.get("/api/status", headers=headers).json()
        assert st["stt"]["live"] is False
        assert st["stt"]["live_model"] == DEFAULT_LIVE_MODEL

        stop = client.post("/api/voice/live/stop", headers=headers)
        assert stop.status_code == 200 and stop.json()["live"] is False
    finally:
        svc.close()
