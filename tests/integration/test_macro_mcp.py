"""Real ProcessContainer through the conversation's HTTP endpoint."""

import asyncio
import json
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from gigas.game_io.input.models import InputState
from gigas.macro._mxc import probe
from gigas.macro.session import Invocation, MacroRequest, MacroSession
from gigas.runtime.codex._notifications import item_activity
from gigas.services._conversation_resources import ConversationResources
from gigas.storage.records import GameIoRecordWriter
from gigas.storage.settings import MacroSettings
from tests.integration.test_conversation_control import notify_goal, until
from tests.integration.test_conversation_execution import Conversation
from tests.integration.test_game_io_mcp import client_for, initialize
from tests.integration.test_game_sequences import call
from tests.integration.test_input_service import Device, Harness, press
from tests.integration.test_project_management import ProjectPeer

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture
def project(tmp_path: "Path") -> "Path":
    project = tmp_path / "project"
    project.mkdir()
    try:
        probe(project)
    except OSError as error:
        if "ACL" in str(error):
            pytest.skip(str(error))
        raise
    return project


@pytest.mark.parametrize("failure", ["probe", "install_skill", "missing_environment"])
def test_unavailable_macro_keeps_normal_tools_and_retries_on_reconnect(
    tmp_path: "Path", monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    project = tmp_path / "project"
    project.mkdir()

    def unavailable(_folder: "Path") -> bytes:
        raise OSError

    async def scenario() -> None:
        game = Harness(GameIoRecordWriter.create(tmp_path / "game"))
        warnings: list[str] = []
        resources = ConversationResources(tmp_path, game.reader, lambda *_: None, warnings.append)
        resources.set_macros(MacroSettings().with_permission("p", project))
        try:
            with monkeypatch.context() as patch:
                if failure == "missing_environment":
                    patch.delenv("SystemDrive", raising=False)
                else:
                    patch.setattr(f"gigas.services._conversation_resources.{failure}", unavailable)
                await resources.prepare_macro_skill()
                config = await resources.prepare_existing(
                    project, game.service.start, project_id="p"
                )
                assert not config.macros
                assert len(warnings) == 1
                assert resources._mcp
                await resources.bind_records("thread")
                server = resources._mcp
                async with client_for(server) as client:
                    await initialize(client, server.url)
                    _, images = await call(client, server.url, "observe")
                    assert len(images) == 1
            await resources.close()
            await resources.prepare_macro_skill()
            monkeypatch.setattr("gigas.services._conversation_resources.probe", lambda _: b"")
            monkeypatch.setattr(
                "gigas.services._conversation_resources.MacroSession",
                Mock(return_value=Mock(spec=MacroSession)),
            )
            config = await resources.prepare_existing(project, game.service.start, project_id="p")
            assert config.macros
        finally:
            await resources.close()
            await game.close()
            game.writer.close()

    asyncio.run(scenario())


def test_turn_release_during_pending_poll(tmp_path: "Path", project: "Path") -> None:
    (project / "play.py").write_text(
        "def run(game):\n    print('start')\n    game.observe()\n"
        "    game.press('A', duration_ms=60000)\n",
        encoding="utf-8",
    )

    async def scenario() -> None:
        game = Harness(GameIoRecordWriter.create(tmp_path / "game"))
        resources = ConversationResources(tmp_path, game.reader, lambda *_: None)
        resources.inputs = game.service
        await resources.prepare_macro_skill()
        resources.dispatch_allowed = lambda: True
        resources.set_macros(MacroSettings().with_permission("p", project))
        await game.service.connect(game.device)
        try:
            for pid in (None, "other", "p"):
                config = await resources.prepare_existing(
                    project, game.service.start, project_id=pid
                )
                assert config.macros == (pid == "p")
                if not config.macros:
                    await resources.close()
            await resources.bind_records("thread")
            server = resources._mcp
            assert server
            url = server.url
            async with client_for(server) as client:
                await initialize(client, url)
                invalid, _ = await call(client, url, "run_macro", path="play.py", wait_s=31)
                assert invalid["code"] == "INVALID_ARGUMENT"
                started, _ = await call(client, url, "run_macro", path="play.py")
                assert started["status"] == "running"
                await asyncio.wait_for(game.device.pressed.wait(), 8)
                current, images = await call(client, url, "poll")
                assert not images
                assert current["kind"] == "macro"
                identifier = current["dispatch_id"]
                assert identifier == started["dispatch_id"]
                busy, _ = await call(client, url, "dispatch", sequence=[press().to_json()])
                assert busy["code"] == "BUSY"
                pending = asyncio.create_task(
                    call(client, url, "poll", dispatch_id=identifier, wait_s=30)
                )
                await asyncio.sleep(0.1)
                assert not pending.done()
                resources.stop_dispatch()
                ended, images = await asyncio.wait_for(pending, 4)
                assert ended["status"] == "interrupted"
                assert ended["observations"] == 1
                assert len(images) == 1
                assert ended["neutral"] == "sent"
                assert game.device.calls[-1] == InputState()
                assert (
                    started.get("stdout", {}).get("text", "") + ended["stdout"]["text"]
                ).strip() == "start"
                second, _ = await call(
                    client, url, "dispatch", sequence=[press("B", 60000).to_json()]
                )
                old, _ = await call(client, url, "cancel", dispatch_id=identifier)
                assert old["dispatch_id"] == identifier
                assert not old.get("stdout", {}).get("text")
                assert (await call(client, url, "poll"))[0]["dispatch_id"] == second["dispatch_id"]
                await call(client, url, "cancel", dispatch_id=second["dispatch_id"])
                (project / "play.py").write_text(
                    "def run(game):\n    game.observe()\n"
                    "    game.press('B', 'RIGHT', duration_ms=15)\n"
                    "    return {'operation_id': 42, 'observation_id': 7}\n",
                    encoding="utf-8",
                )
                ids = []
                for debug in (False, True, False):
                    result, images = await call(
                        client, url, "run_macro", path="play.py", debug=debug, wait_s=10
                    )
                    assert result["status"] == "completed", result
                    assert result["value"] == {"operation_id": 42, "observation_id": 7}
                    assert result["inputs"] == 2
                    assert result["observations"] == 1
                    assert len(images) == 1
                    ids.append(result["dispatch_id"])
        finally:
            await resources.close()
            await game.close()
            game.writer.close()

        directory = project / "records/thread"
        events = [
            json.loads(line) for line in (directory / "events.jsonl").read_bytes().splitlines()
        ]
        frames = {
            event["payload"]["observation_id"]: directory / event["payload"]["image_path"]
            for event in events
            if event["type"] == "observation.recorded"
        }
        assert len(frames) == 6
        for index, dispatch_id in enumerate(ids):
            records = [
                record for record in events if record["payload"].get("dispatch_id") == dispatch_id
            ]
            assert [record["type"] for record in records] == [
                "macro.started",
                *(["macro.input"] * 2 if index == 1 else []),
                "macro.finished",
            ]
            assert records[-1]["payload"]["neutral"] == "sent"
            assert records[-1]["payload"]["value"] == {"operation_id": 42, "observation_id": 7}
            assert frames[records[-1]["payload"]["observation_id"]].is_file()
            if index == 1:
                assert [event["payload"]["state"]["buttons"] for event in records[1:-1]] == [
                    ["B", "RIGHT"],
                    [],
                ]

    asyncio.run(scenario())


def test_goal_turn_boundary_releases_macro_before_continuation(
    tmp_path: "Path", project: "Path"
) -> None:
    (project / "hold.py").write_text(
        "def run(game):\n    game.press('B', duration_ms=60000)\n", encoding="utf-8"
    )

    async def scenario() -> None:
        peer = ProjectPeer(project, count=0)
        chat = Conversation(tmp_path, peer=peer)
        device = Device()
        await chat.connection.open()
        await chat.inputs.connect(device)
        try:
            await chat.selection.new(peer.project.id, release=chat.resources.close)
            await chat.resources.prepare_macro_skill()
            chat.resources.set_macros(MacroSettings().with_permission(peer.project.id, project))
            async with asyncio.timeout(10):
                starting = asyncio.create_task(chat.execution.set_goal("続行"))
                await until(lambda: peer.goal is not None)
                notify_goal(chat, peer.goal)
                assert await starting
            chat.turn("turn/started")
            server = chat.resources._mcp
            assert server
            async with client_for(server) as client:
                await initialize(client, server.url)
                started, _ = await call(client, server.url, "run_macro", path="hold.py")
                assert started["status"] == "running"
                await asyncio.wait_for(device.pressed.wait(), 8)
                chat.turn("turn/completed")
                refused, _ = await call(client, server.url, "run_macro", path="hold.py")
                assert refused["code"] == "INPUT_DISABLED"
                chat.turn("turn/started", "turn-2")
                ended, _ = await call(
                    client, server.url, "poll", dispatch_id=started["dispatch_id"], wait_s=4
                )
                assert ended["status"] == "interrupted"
                assert ended["neutral"] == "sent"
                assert device.calls == ["open", InputState(("B",)), InputState()]
                assert (await call(client, server.url, "poll"))[0] == {"status": "idle"}
                chat.turn("turn/completed", "turn-2")
        finally:
            await chat.close()
            await chat.inputs.close()

    asyncio.run(scenario())


def test_new_request_recovers_after_failed_preparation(
    project: "Path", monkeypatch: pytest.MonkeyPatch
) -> None:
    source = project / "startup.py"
    source.write_text(
        "from pathlib import Path\nPath('ran').touch()\ndef run(game): return 7\n", encoding="utf-8"
    )

    def fail(_path: "Path") -> None:
        message = "startup failed"
        raise OSError(message)

    async def scenario() -> None:
        async def reject(_state: InputState) -> None:
            pytest.fail("unexpected input")

        with monkeypatch.context() as patch:
            patch.setattr("gigas.macro._process.Process", fail)
            session = MacroSession(project)
            failed = Invocation(session, MacroRequest(source.name))
            await failed.drive(reject)
            await failed.finish()
            assert failed.reason == "startup_error"
        try:
            assert not (project / "ran").exists()
            retry = Invocation(session, MacroRequest(source.name))
            await retry.drive(reject)
            await retry.finish()
            assert retry.value == 7
        finally:
            await session.close()

    asyncio.run(scenario())


def test_macro_activity_retains_output_lines_and_traceback() -> None:
    data = {
        "kind": "macro",
        "stdout": {"text": "one\ntwo", "truncated": True},
        "stderr": {"text": "failure"},
        "traceback": "trace\nline",
    }
    event = item_activity(
        "turn",
        "tool",
        {
            "type": "mcpToolCall",
            "server": "gigas_test",
            "tool": "run_macro",
            "status": "failed",
            "arguments": {},
            "result": {"content": [{"type": "text", "text": json.dumps(data)}]},
        },
    )
    assert event
    assert "one\ntwo" in event.details
    assert "failure" in event.details
    assert "trace\nline" in event.details
    assert "先頭を省略" in event.details
