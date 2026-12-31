"""Tests for desktop voice endpoints (opt-in recorder, barge-in, STT, cancel)."""

from __future__ import annotations

from starlette.testclient import TestClient

from freefall.audio.recorder import FakeRecorder
from freefall.desktop import DesktopService, create_app


def _make_voice_client(tmp_path):
    # FakeSTT paces output at ~3 words/s; amplitude ~0x1000 (~-18 dBFS) clears the silence gate.
    rec = FakeRecorder(pcm=b"\x00\x10" * 32000, rate=16000)
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:remember editor = VS Code",
        tts_spec="fake:test",
        recorder=rec,
        use_credentials_vault=False,
    )
    app = create_app(svc, api_token="voice-tok")
    return TestClient(app, base_url="http://127.0.0.1:8787"), svc, rec, {"X-Atlas-Token": "voice-tok"}


def test_voice_auth_and_barge_in_transcribe_submit(tmp_path):
    client, svc, rec, headers = _make_voice_client(tmp_path)
    try:
        assert client.post("/api/voice/start").status_code == 401
        assert client.post("/api/voice/stop").status_code == 401

        start = client.post("/api/voice/start", headers=headers)
        assert start.status_code == 200
        assert start.json()["listening"] is True
        assert rec.active is True
        assert svc._tts.stops == 1  # barge-in stopped TTS

        stop = client.post("/api/voice/stop", headers=headers, json={"submit": True})
        assert stop.status_code == 200
        body = stop.json()
        assert body["transcript"] == "remember editor = VS Code"
        assert body["command"]["task"]["state"] == "COMPLETED"
        assert svc.memory.get("preference", "editor").value == "VS Code"
        assert rec.active is False
    finally:
        svc.close()


def test_voice_cancel_discards_without_transcribe(tmp_path):
    client, svc, rec, headers = _make_voice_client(tmp_path)
    try:
        client.post("/api/voice/start", headers=headers)
        assert rec.active is True
        c = client.post("/api/voice/cancel", headers=headers)
        assert c.status_code == 200
        assert c.json()["listening"] is False
        assert rec.cancelled is True
        assert rec.active is False
    finally:
        svc.close()


def test_silence_gate_skips_quiet_audio(tmp_path):
    quiet = FakeRecorder(pcm=b"\x01\x00" * 32000, rate=16000)
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:Thank you.",
        tts_spec="fake:test",
        recorder=quiet,
        use_credentials_vault=False,
    )
    app = create_app(svc, api_token="voice-tok")
    client = TestClient(app, base_url="http://127.0.0.1:8787")
    headers = {"X-Atlas-Token": "voice-tok"}
    try:
        client.post("/api/voice/start", headers=headers)
        res = client.post("/api/voice/stop", headers=headers, json={"submit": True}).json()
        assert res["transcript"] == ""
        assert res["skipped"] == "silence"
    finally:
        svc.close()


def test_stt_429_falls_back_to_next_provider(tmp_path, monkeypatch):
    import asyncio

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="groq:whisper-large-v3-turbo",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    tried: list[str] = []

    class _FakeSTT:
        def __init__(self, spec: str):
            self.spec = spec
            self.vendor = spec.split(":", 1)[0]
            self.prompt = ""

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            tried.append(self.spec)
            if self.spec == "groq:whisper-large-v3-turbo":
                raise RuntimeError("STT HTTP 429: Rate limit reached")
            return "open chrome"

    monkeypatch.setattr("freefall.desktop.service.make_stt", lambda spec, cfg: _FakeSTT(spec))
    monkeypatch.setenv("GROQ_API_KEY", "dummy-groq")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")
    try:
        res = asyncio.run(svc.transcribe_pcm(b"\x00\x10" * 32000, 16000, submit=False))
        assert res["transcript"] == "open chrome"
        assert tried == ["groq:whisper-large-v3-turbo", "groq:whisper-large-v3"]
        assert res["stt"] == "groq:whisper-large-v3"
        assert "groq:whisper-large-v3-turbo" in svc._stt_cooldowns
    finally:
        svc.close()


def test_voice_sleep_wake_and_close_atlas_approval(tmp_path):
    import asyncio

    events: list[tuple[str, str]] = []
    shutdown_called = []

    async def scenario():
        svc = DesktopService(
            memory_path=tmp_path / "memory.sqlite",
            pairing_path=tmp_path / "pairing.sqlite",
            stt_spec="fake:noop",
            tts_spec="fake:test",
            use_credentials_vault=False,
        )
        svc.set_overlay_listener(lambda s, t: events.append((s, t)))
        svc.set_shutdown_callback(lambda: shutdown_called.append(True))
        pcm = b"\x00\x10" * 32000
        try:
            # 1. Sleep / pause listening.
            svc.stt_spec = "fake:stop listening"
            r1 = await svc.transcribe_pcm(pcm, 16000, submit=True)
            assert svc.voice_paused is True
            assert any(s == "paused" for s, _ in events)
            assert r1["command"]["task"]["state"] == "COMPLETED"

            # 2. Random command while paused is silently ignored.
            svc.stt_spec = "fake:list windows"
            r2 = await svc.transcribe_pcm(pcm, 16000, submit=True)
            assert r2.get("skipped") == "paused"
            assert svc.voice_paused is True

            # 3. Wake with "atlas".
            svc.stt_spec = "fake:atlas"
            r3 = await svc.transcribe_pcm(pcm, 16000, submit=True)
            assert r3.get("woke") is True
            assert svc.voice_paused is False

            # 4. "close atlas" asks approval: deny keeps it running.
            t_deny = asyncio.create_task(svc.submit_command("close atlas"))
            await asyncio.sleep(0.05)
            assert svc._pending_approval is not None
            svc.resolve_approval(False)
            await t_deny
            assert shutdown_called == []

            # 5. "close atlas" approved calls shutdown callback.
            t_ok = asyncio.create_task(svc.submit_command("close atlas"))
            await asyncio.sleep(0.05)
            assert svc._pending_approval is not None
            svc.resolve_approval(True)
            await t_ok
            assert shutdown_called == [True]
        finally:
            svc.close()

    asyncio.run(scenario())


def test_leading_atlas_prefix_executes_command_immediately(tmp_path):
    import asyncio

    async def scenario():
        svc = DesktopService(
            memory_path=tmp_path / "memory.sqlite",
            pairing_path=tmp_path / "pairing.sqlite",
            stt_spec="fake:ATLAS, list windows",
            tts_spec="fake:test",
            use_credentials_vault=False,
        )
        svc.voice_paused = True
        try:
            res = await svc.transcribe_pcm(b"\x00\x10" * 32000, 16000, submit=True)
            assert svc.voice_paused is False
            assert res["command"]["task"]["description"] == "list windows"
            assert res["command"]["task"]["state"] == "COMPLETED"
        finally:
            svc.close()

    asyncio.run(scenario())


def test_voice_atlas_interrupts_thinking_uses_interrupt_prompt_and_replaces_turn(tmp_path, monkeypatch):
    import asyncio

    from freefall.desktop.service import _INTERRUPT_STT_PROMPT

    prompts_seen: list[str | None] = []
    events: list[tuple[str, str]] = []
    next_text = {"val": "ATLAS"}

    class _MockSTT:
        def __init__(self, spec: str):
            self.vendor = "groq"
            self.prompt = ""

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            prompts_seen.append(self.prompt)
            return next_text["val"]

    async def scenario():
        svc = DesktopService(
            memory_path=tmp_path / "memory.sqlite",
            pairing_path=tmp_path / "pairing.sqlite",
            stt_spec="groq:whisper-large-v3-turbo",
            tts_spec="fake:test",
            use_credentials_vault=False,
        )
        svc.set_overlay_listener(lambda s, t, *_args: events.append((s, t)))
        monkeypatch.setattr("freefall.desktop.service.make_stt", lambda spec, cfg: _MockSTT(spec))
        monkeypatch.setenv("GROQ_API_KEY", "dummy-groq")
        pcm = b"\x00\x10" * 16000

        class _FakeHF:
            def __init__(self):
                self.active = True
                self.is_busy = True
                self.interrupted = 0
                self.replaced = None

            def interrupt_turn(self) -> bool:
                self.interrupted += 1
                self.is_busy = False
                return True

            def replace_turn(self, coro_factory) -> None:
                self.replaced = coro_factory

        try:
            # 1. Bare "ATLAS" while thinking (even before a Task object exists) uses interrupt prompt & unlocks.
            hf = _FakeHF()
            svc._handsfree = hf
            next_text["val"] = "ATLAS"
            await svc._handle_voice_approval(pcm, 16000)
            assert prompts_seen[-1] == _INTERRUPT_STT_PROMPT
            assert hf.interrupted == 1
            assert any(s == "listening" and "Interrupted" in t for s, t in events)

            # 2. "ATLAS, list windows" while thinking interrupts and dispatches the new command.
            hf2 = _FakeHF()
            svc._handsfree = hf2
            next_text["val"] = "ATLAS, list windows"
            await svc._handle_voice_approval(pcm, 16000)
            assert hf2.interrupted == 1
            assert hf2.replaced is not None
            reply = await hf2.replaced()
            assert "window" in reply.lower()
        finally:
            svc._handsfree = None
            svc.close()

    asyncio.run(scenario())


def test_stt_cloud_only_skips_local_and_orders_flash_preview(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "dummy-groq")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")
    monkeypatch.setattr("freefall.audio.local_speech.downloaded", lambda: "whisper:small")
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="groq:whisper-large-v3-turbo",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    try:
        full_cands = svc._stt_candidates(cloud_only=False)
        fast_cands = svc._stt_candidates(cloud_only=True)
        assert "whisper:small" in full_cands
        assert "whisper:small" not in fast_cands
        # gemini-3-flash-preview precedes gemini-flash-lite-latest (faster, no >8s timeout).
        assert fast_cands.index("gemini:gemini-3-flash-preview") < fast_cands.index("gemini:gemini-flash-lite-latest")
        # Already-warm offline model is only appended when allow_warm_local=True.
        class _WarmModel:
            spec = "whisper:small"

        monkeypatch.setattr("freefall.audio.local_speech._model", _WarmModel())
        warm_cands = svc._stt_candidates(cloud_only=True, allow_warm_local=True)
        assert warm_cands[-1] == "whisper:small"
        assert "whisper:small" not in svc._stt_candidates(cloud_only=True)
        # Local offline models are NEVER excluded by cloud cooldowns.
        svc._cooldowns.set("stt:whisper:small", 300.0)
        assert "whisper:small" in svc._stt_candidates(cloud_only=False)
    finally:
        svc.close()


def test_transcribe_emits_offline_status_and_live_transcript_preview(tmp_path, monkeypatch):
    import asyncio

    events: list[tuple[str, str]] = []

    class _LocalFakeSTT:
        vendor = ""
        prompt = ""

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            return "list windows"

    monkeypatch.setattr("freefall.desktop.service.make_stt", lambda spec, cfg: _LocalFakeSTT())
    monkeypatch.setattr("freefall.audio.local_speech.downloaded", lambda: "whisper:small")
    monkeypatch.setattr("freefall.audio.local_speech.preload", lambda spec: None)
    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="whisper:small",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    svc.set_overlay_listener(lambda s, t, *_args: events.append((s, t)))
    try:
        res = asyncio.run(svc.transcribe_pcm(b"\x00\x10" * 16000, 16000, submit=True))
        assert res["transcript"] == "list windows"
        texts = [t for _s, t in events]
        assert any("Working (offline)" in t for t in texts)
        assert any("list windows" in t for t in texts)
        assert not any("Step " in t for t in texts)
    finally:
        svc.close()


def test_natural_voice_settings_and_tts_toggle(tmp_path, monkeypatch):
    import asyncio
    import json

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    monkeypatch.setattr(
        svc,
        "_get_voice_profiles",
        lambda: [
            {"name": "Microsoft David Desktop", "gender": "Male", "culture": "en-US"},
            {"name": "Microsoft Zira Desktop", "gender": "Female", "culture": "en-US"},
        ],
    )
    try:
        # Initially off.
        assert svc.tts_enabled is False

        # "change your voice to female" switches to Zira AND enables speech!
        r1 = asyncio.run(svc.submit_command("change your voice to female"))
        assert r1["task"]["state"] == "COMPLETED"
        assert svc.tts_voice == "Microsoft Zira Desktop"
        assert svc.tts_enabled is True
        assert "Microsoft Zira Desktop" in r1["reply"]

        # "switch to male voice" switches to David.
        r2 = asyncio.run(svc.submit_command("switch to male voice"))
        assert svc.tts_voice == "Microsoft David Desktop"
        assert svc.tts_enabled is True
        assert "David" in r2["reply"]

        # "speak faster" bumps speed from 1.0 -> 1.2.
        r3 = asyncio.run(svc.submit_command("speak faster"))
        assert svc.tts_speed == 1.2
        assert "1.2x" in r3["reply"]

        # "please stop speaking" mutes TTS output WITHOUT pausing mic listening!
        r4 = asyncio.run(svc.submit_command("please stop speaking"))
        assert svc.tts_enabled is False
        assert svc.voice_paused is False
        assert svc._tts.stops >= 1
        assert "stopped speaking" in r4["reply"].lower()

        # "can u speak right now" re-enables speech and speaks immediately.
        r5 = asyncio.run(svc.submit_command("can u speak right now"))
        assert svc.tts_enabled is True
        assert "yes, i can speak now" in r5["reply"].lower()

        # AgentCore tool selection includes set_atlas_settings for natural voice requests.
        from freefall.desktop.agent import select_tools_for_query

        tool_names = [t["function"]["name"] for t in select_tools_for_query("talk like a woman slower")]
        assert "set_atlas_settings" in tool_names

        # Prefs persistence helper stores tts settings cleanly.
        svc.use_vault = True
        svc._prefs_path = tmp_path / "desktop_prefs.json"
        svc._save_prefs()
        saved = json.loads(svc._prefs_path.read_text(encoding="utf-8"))
        assert saved["tts_voice"] == "Microsoft David Desktop"
        assert saved["tts_enabled"] is True
        assert saved["tts_speed"] == 1.2
    finally:
        svc.close()


def test_agent_set_atlas_settings_tool_calls_service(tmp_path, monkeypatch):
    import asyncio
    from freefall.desktop.agent import AgentCore
    from freefall.tasks.state import TaskExecution, TaskState

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    monkeypatch.setattr(
        svc,
        "_get_voice_profiles",
        lambda: [
            {"name": "Microsoft David Desktop", "gender": "Male", "culture": "en-US"},
            {"name": "Microsoft Zira Desktop", "gender": "Female", "culture": "en-US"},
        ],
    )
    try:
        t = TaskExecution(task_id=91, description="set voice")
        t.transition(TaskState.PLANNING)
        t.transition(TaskState.EXECUTING)
        res = asyncio.run(
            svc.agent._execute_tool(
                t,
                "set_atlas_settings",
                {"tts_voice": "female", "tts_speed": 0.9},
            )
        )
        assert res["ok"] is True
        assert res["tts_voice"] == "Microsoft Zira Desktop"
        assert res["tts_enabled"] is True
        assert svc.tts_speed == 0.9
    finally:
        svc.close()


def test_single_voice_guard_cancels_previous_and_skips_during_live_voice(tmp_path):
    import asyncio

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    svc.tts_enabled = True
    try:
        # While Gemini 4 Live is active, _finish_reply MUST NOT fire a second TTS voice!
        class _ActiveLive:
            active = True

        svc._live_voice = _ActiveLive()
        asyncio.run(svc.submit_command("hi"))
        assert svc._tts.spoken == []

        # When Live Voice stops, normal TTS speaks again and cancels any prior in-flight task.
        svc._live_voice = None
        started = asyncio.Event()
        spoken: list[str] = []

        async def slow_speak(text: str) -> None:
            if text == "first":
                started.set()
                await asyncio.sleep(5.0)
            spoken.append(text)

        svc._tts.speak = slow_speak  # type: ignore[method-assign]

        async def scenario():
            t1 = asyncio.create_task(svc._safe_speak("first"))
            svc._speak_task = t1
            await started.wait()
            svc.stop_speaking()
            await t1
            await svc._safe_speak("second")

        asyncio.run(scenario())
        assert spoken == ["second"]
    finally:
        svc.close()


def test_speech_stops_on_next_command_handsfree_stop_and_close(tmp_path):
    import asyncio
    from freefall.audio.handsfree import HandsFreeVoiceLoop

    svc = DesktopService(
        memory_path=tmp_path / "memory.sqlite",
        pairing_path=tmp_path / "pairing.sqlite",
        stt_spec="fake:test",
        tts_spec="fake:test",
        use_credentials_vault=False,
    )
    svc.tts_enabled = True
    try:
        # 1. Next command immediately stops any ongoing speech.
        stops_before = svc._tts.stops
        asyncio.run(svc.submit_command("hi"))
        assert svc._tts.stops > stops_before

        # 2. Stopping hands-free immediately stops speech.
        stops_before = svc._tts.stops
        svc.stop_handsfree()
        assert svc._tts.stops > stops_before

        # 3. HandsFreeVoiceLoop calls on_barge_in when user starts speaking.
        barged: list[bool] = []
        hf = HandsFreeVoiceLoop(
            on_utterance=lambda _p, _r: asyncio.sleep(0, result=""),
            on_barge_in=lambda: barged.append(True),
        )
        assert hf._on_barge_in is not None
        hf._on_barge_in()
        assert barged == [True]

        # 4. Closing ATLAS sets _closing and suppresses new TTS on exit.
        spoken_before = len(svc._tts.spoken)
        svc._closing = True
        asyncio.run(svc.submit_command("hi"))
        assert len(svc._tts.spoken) == spoken_before
    finally:
        svc.close()


def test_phonetic_command_repair_srt_stripping_and_gain_boost():
    import array
    from freefall.audio.stt import normalize_pcm_gain
    from freefall.audio.utterance import clean_transcript
    from freefall.desktop.patterns import repair_command_transcript

    # Common real-world Whisper mishearings repaired strictly in command phrases:
    assert repair_command_transcript("open crone") == "open chrome"
    assert repair_command_transcript("Open comb") == "Open chrome"
    assert repair_command_transcript("twist to comb") == "switch to chrome"
    assert repair_command_transcript("which to firefox") == "switch to firefox"
    assert repair_command_transcript("open what's up") == "open whatsapp"
    assert repair_command_transcript("switch to anti-gravity") == "switch to antigravity"
    assert repair_command_transcript("open you tube") == "open youtube"
    # General non-command sentences are left untouched:
    assert repair_command_transcript("what is the weather in sikkim tomorrow") == "what is the weather in sikkim tomorrow"

    # SRT timestamps and pure silence hallucinations dropped cleanly:
    assert clean_transcript("00:00:00.000 --> 00:00:01.000\nOpen Chrome") == "Open Chrome"
    assert clean_transcript("00:00:00.000 --> 00:00:01.000\nThank you.") == ""
    assert clean_transcript("you") == ""

    # Quiet mic audio is boosted without clipping:
    quiet = array.array("h", [0, 1200, -1200, 800] * 100).tobytes()
    boosted = array.array("h")
    boosted.frombytes(normalize_pcm_gain(quiet))
    assert max(abs(x) for x in boosted) > 5000
    assert max(abs(x) for x in boosted) <= 32767
