"""Benchmark the complete transfer using synthetic video or supplied local OCR fixtures."""

import asyncio
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
from tests.integration.test_input_service import Device, press
from tests.integration.test_observation_storage import sample_frame

from gigas.game_io.input.models import InputState
from gigas.macro.session import Invocation, MacroRequest, MacroSession
from gigas.services.input import InputService, OperationResult

BENCH = """
from time import perf_counter as clock
def run(game):
    times=[]
    for _ in range(40):
        start=clock()
        image=game.observe().bgr
        done=clock()
        if image[0,0,0]==7:
            game.press('A',10)
        times.append([start,done])
    return times
"""

OCR = """
from time import perf_counter as clock
def run(game,*,count):
    start=clock()
    from rapidocr import RapidOCR
    engine=RapidOCR(params={'Global.log_level':'error','EngineConfig.onnxruntime.intra_op_num_threads':2,'EngineConfig.onnxruntime.inter_op_num_threads':1})
    times=[clock()-start]
    for _ in range(count):
        image=game.observe().bgr
        start=clock()
        result=engine(image)
        times.append([clock()-start,result.txts])
    return times
"""


def stats(values):
    return np.round(np.percentile(np.array(values) * 1000, [50, 95, 100]), 3).tolist()


async def check(project, files):
    service, device = InputService(), Device()
    await service.connect(device)
    script = project / "bench.py"
    script.write_text(OCR if files else BENCH)
    start = time.perf_counter()
    session = MacroSession(project)
    try:
        await session.ready()
        print("cold", round(time.perf_counter() - start, 3))
        if files:
            frames = []
            for file in files:
                pixels = cv2.imread(file)
                h, w = pixels.shape[:2]
                frames.append(replace(sample_frame(w, h), bgr=pixels.tobytes()))
            source = iter(frames * 2)
            invocation = Invocation(
                session,
                MacroRequest("bench.py", args={"count": len(frames) * 2}),
                latest=lambda: next(source),
            )
            accepted = service.start_macro(invocation.drive)
            assert not isinstance(accepted, OperationResult)
            result = await accepted[1]
            await invocation.finish()
            print(
                ascii(invocation.value), ascii(invocation.error), ascii(invocation.output())[-600:]
            )
            assert invocation.reason == "completed"
            assert result.code == "OK"
            return
        frame = replace(sample_frame(1920, 1080), bgr=bytes([7]) * (1920 * 1080 * 3))
        for resolution in ["640x360", "960x540", "hd", "full_hd", "original"]:
            await session.ready()
            changes = []
            invocation = Invocation(
                session, MacroRequest("bench.py"), latest=lambda: frame, resolution=resolution
            )
            start = time.perf_counter()
            accepted = service.start_macro(
                invocation.drive,
                lambda s, _, target=changes: target.append((s, time.perf_counter())),
            )
            assert not isinstance(accepted, OperationResult)
            result = await accepted[1]
            await invocation.finish()
            assert result.code == "OK"
            assert invocation.reason == "completed", invocation.error
            assert len(changes) == 80
            print(
                resolution,
                "warm ms",
                round((invocation.value[0][0] - start) * 1000, 3),
                "observe",
                stats([end - begin for begin, end in invocation.value]),
                "press",
                stats([changes[2 * i][1] - end for i, (_, end) in enumerate(invocation.value)]),
                "hold error",
                stats([changes[2 * i + 1][1] - changes[2 * i][1] - 0.01 for i in range(40)]),
            )
        for _ in range(10):
            accepted = service.start((press("A", 10),))
            assert not isinstance(accepted, OperationResult)
            assert (await accepted[1]).code == "OK"
            assert device.calls[-1] == InputState()
    finally:
        await session.close()
        await service.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=sys.argv[1], prefix="gigas-timing-") as tmp:
        asyncio.run(asyncio.wait_for(check(Path(tmp), sys.argv[2:]), 90))
