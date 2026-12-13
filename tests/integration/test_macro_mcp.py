"""Real ProcessContainer through the conversation's HTTP endpoint."""

import asyncio
from typing import TYPE_CHECKING

import pytest

from gigas.game_io.input.models import InputState
from gigas.macro._mxc import probe
from gigas.services._conversation_resources import ConversationResources
from gigas.storage.records import GameIoRecordWriter
from gigas.storage.settings import MacroSettings
from tests.integration.test_game_io_mcp import client_for, initialize
from tests.integration.test_game_sequences import call
from tests.integration.test_input_service import Harness, press

if TYPE_CHECKING:
    from pathlib import Path


def test_turn_release_during_pending_poll(tmp_path: "Path") -> None:
    project = tmp_path / "project"
    project.mkdir()
    try:
        probe(project)
    except OSError as error:
        if "ACL" in str(error):
            pytest.skip(str(error))
        raise
    (project / "play.py").write_text(
        "def run(game):\n    print('start')\n    game.observe()\n    game.press('A', 60000)\n",
        encoding="utf-8",
    )

    async def scenario() -> None:
        game = Harness(GameIoRecordWriter.create(tmp_path / "game"))
        resources = ConversationResources(tmp_path, game.reader, lambda *_: None)
        resources.inputs = game.service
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
        finally:
            await resources.close()
            await game.close()
            game.writer.close()

    asyncio.run(scenario())
