"""Exercise the product worker and service on disposable local data."""

import _winapi
import asyncio
import os
import py_compile
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import win32security as sec
from tests.integration.test_input_service import Device
from tests.integration.test_observation_storage import sample_frame

from gigas.game_io.input.models import InputState
from gigas.macro.session import Invocation, MacroRequest, MacroSession
from gigas.services.input import InputService, OperationResult


def acl(path):
    dacl = sec.GetNamedSecurityInfo(
        str(path), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION
    ).GetSecurityDescriptorDacl()
    return [
        (dacl.GetAce(i)[:2], sec.ConvertSidToStringSid(dacl.GetAce(i)[2]))
        for i in range(dacl.GetAceCount())
    ]


async def check(root):
    project = root / "test"
    project.mkdir()
    other = root / "other"
    other.mkdir()
    fake = other / "canary"
    fake.write_bytes(b"outside")
    (project / "hard").hardlink_to(fake)
    _winapi.CreateJunction(str(other), str(project / "junction"))
    helper = project / "helper.py"
    helper.write_text("value=41")
    py_compile.compile(str(helper), doraise=True)
    script = project / "run.py"
    script.write_text("""import helper
from pathlib import Path
def play(game, *, n):
    import ctypes as c, socket, subprocess,sys
    token=c.c_void_p()
    adv=c.windll.advapi32
    assert adv.OpenProcessToken(c.c_void_p(-1), 8, c.byref(token))
    try:
        priv=c.create_string_buffer(4096)
        assert adv.GetTokenInformation(token, 3, priv, len(priv), c.byref(c.c_uint()))
        count=c.c_uint.from_buffer(priv).value
        shutdown=c.c_uint64()
        assert adv.LookupPrivilegeValueW(None, "SeShutdownPrivilege", c.byref(shutdown))
        assert shutdown.value not in [
            c.c_uint64.from_buffer(priv, 4+12*i).value for i in range(count)
        ]
    finally:
        c.windll.kernel32.CloseHandle(token)
    with socket.socket() as sock:
        sock.settimeout(1)
        assert sock.connect_ex(("127.0.0.1", 1))==10013
    try:
        subprocess.run([sys.executable, "-ISB", "-c","pass"],check=True)
    except OSError as exc:
        assert exc.winerror==1816
    else:
        raise AssertionError
    for outside in ['junction/canary','../other/canary']:
        try:
            Path(outside).read_bytes()
        except PermissionError:
            continue
        raise AssertionError(outside)
    print("hello")
    print("separate",file=sys.stderr)
    Path('state').write_bytes(b'persist')
    try:
        game.press(touch=(1,2),duration_ms=2)
    except ValueError:
        pass
    else:
        raise AssertionError()
    with game.hold('B'),game.hold('RIGHT') as direction:
        direction.set("UP")
    return helper.value+n+1
""")
    py_compile.compile(str(script), doraise=True)
    original = {p: acl(p) for p in (project, helper, script, fake)}
    service, device = InputService(), Device()
    await service.connect(device)
    start = time.perf_counter()
    session = MacroSession(project)

    async def run(mode, code, *, stop=False, limit=5, entrypoint="run", args=None):
        await session.ready()
        if code:
            script.write_text(code)
        device.pressed.clear()
        device.calls.clear()
        invocation = Invocation(session, MacroRequest("run.py", entrypoint, args or {}, limit))
        if mode == "branch":
            first = replace(sample_frame(1280, 720), bgr=bytes([2, 3, 4]) * (1280 * 720))
            frames = iter([first, first, None, replace(first, bgr=bytes(len(first.bgr)))])
            invocation.latest = lambda: next(frames)
            invocation.resolution = "640x360"
        publishing = threading.Event()
        resume = threading.Event()
        if mode == "transfer":
            worker = await session.ready()
            publish = worker._publish

            def paused(*args):
                publishing.set()
                assert resume.wait(5)
                return publish(*args)

            worker._publish = paused
            invocation.latest = sample_frame
        admitted = service.start_macro(invocation.drive)
        assert not isinstance(admitted, OperationResult)
        if stop:
            await asyncio.wait_for(device.pressed.wait(), 3)
            if mode == "transfer":
                assert await asyncio.to_thread(publishing.wait, 3)
            else:
                await asyncio.sleep(0.04)
            service.stop()
        at = time.perf_counter()
        result = await asyncio.wait_for(admitted[1], 8)
        elapsed = time.perf_counter() - at
        await invocation.finish()
        resume.set()
        output = invocation.output()
        print(
            mode,
            invocation.reason,
            result.code,
            result.neutral,
            round(elapsed * 1000, 2),
            ascii(invocation.error[-300:]),
        )
        if mode == "normal":
            assert device.calls == [
                InputState(("B",)),
                InputState(("B", "RIGHT")),
                InputState(("B", "UP")),
                InputState(("B",)),
                InputState(),
            ]
            assert output["stdout"]["text"].strip() == "hello"
            assert output["stderr"]["text"].strip() == "separate"
            assert not invocation.output()["stdout"]["text"]
            assert invocation.value == 44
        if mode == "flood":
            assert output["stderr"]["truncated"]
        if stop or mode in ("crash", "deadline", "exception", "broken"):
            assert device.calls == [InputState(("A",)), InputState()]
            assert result.neutral == "sent"
        if stop:
            assert elapsed < 1
            assert result.code == "INTERRUPTED"
        return invocation.reason

    try:
        await session.ready()
        assert original == {p: acl(p) for p in original}
        print("cold seconds", time.perf_counter() - start)
        for path in [helper, script]:
            stamp = path.stat().st_mtime_ns
            path.write_text(path.read_text().replace("41", "42").replace("n+1", "n+2"))
            os.utime(path, ns=(stamp, stamp))
        assert await run("normal", None, entrypoint="play", args={"n": 0}) == "completed"
        assert await run("import", "while True: pass", limit=0.1) == "timeout"
        pre = "import os, sys\ndef run(game):\n    with game.hold('A'):\n        "
        assert await run("loop", pre + "while True: pass", stop=True) == "interrupted"
        assert (
            await run("flood", pre + "while True: sys.stderr.write('x'*8192)", stop=True)
            == "interrupted"
        )
        assert await run("deadline", pre + "game.wait(3600000)", limit=0.2) == "timeout"
        assert await run("transfer", pre + "game.observe()", stop=True) == "interrupted"
        assert await run("crash", pre + "os._exit(7)") == "protocol_error"
        assert (
            await run("broken", pre + "os.closerange(3,512)\n        while True: pass")
            == "protocol_error"
        )
        assert await run("exception", pre + "raise RuntimeError('expected')") == "exception"
        assert (
            await run(
                "reuse",
                "from pathlib import Path\ndef run(game):\n"
                "    assert Path('state').read_bytes()==b'persist'\n    game.press('B',5)",
            )
            == "completed"
        )
        assert (
            await run(
                "branch",
                """def run(game):
    a=game.observe().bgr
    before=a[:4,:4]
    assert not a.flags.writeable and a.shape==(360,640,3)
    assert a[0,0].tolist()==[2,3,4]
    assert (a==game.observe().bgr).all()
    game.press("A",2)
    try:
        game.observe()
    except RuntimeError:
        pass
    else:
        raise AssertionError()
    if game.observe().bgr[0,0,0]==2:
        game.press("A",2)
    assert before[0,0].tolist()==[2,3,4]
""",
            )
            == "completed"
        )
        assert device.calls == [InputState(("A",)), InputState()]
        assert fake.read_bytes() == b"outside"
    finally:
        await service.close()
        await session.close()
    assert original == {p: acl(p) for p in original}
    assert not any(value.startswith("S-1-15-2-") for _, value in acl(project / "state"))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=sys.argv[1], prefix="gigas-test-") as tmp:
        asyncio.run(asyncio.wait_for(check(Path(tmp)), 60))
