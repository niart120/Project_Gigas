"""Run access checks in the isolated child with test-only objects."""

import ctypes as c
import importlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np


def denied(fn):
    try:
        fn()
    except OSError as e:
        return [e.errno, e.winerror]
    return "PERMITTED"


def test():
    here = Path.cwd()
    sys.path.insert(0, str(here))
    helper = importlib.import_module("helper")
    assert helper.value == 42
    image = np.arange(36, dtype=np.uint8).reshape(6, 6)
    assert cv2.minMaxLoc(cv2.matchTemplate(image, image[:3, :3], cv2.TM_SQDIFF))[2] == (0, 0)
    old = Path(sys.argv[1])
    other = Path(sys.argv[2])
    port = int(sys.argv[3])
    note = here / "state"
    assert str(note.exists()) == sys.argv[6]
    if note.exists():
        assert note.read_bytes() == b"ok"
    note.write_bytes(b"ok")
    sample = here / "scratch"
    sample.write_bytes(b"delete")
    sample.unlink()

    def spawn():
        subprocess.run([sys.executable, "-ISB", "-c", "pass"], timeout=3, check=True)

    token = c.c_void_p()
    adv = c.windll.advapi32
    assert adv.OpenProcessToken(c.c_void_p(-1), 8, c.byref(token))

    def token_value(index):
        v = c.c_uint()
        assert adv.GetTokenInformation(token, index, c.byref(v), 4, c.byref(c.c_uint()))
        return v.value

    assert token_value(29)
    priv = c.create_string_buffer(4096)
    assert adv.GetTokenInformation(token, 3, priv, 4096, c.byref(c.c_uint()))
    count = c.c_uint.from_buffer(priv).value
    assert int(sys.argv[4]) not in [
        c.c_uint64.from_buffer(priv, 4 + i * 12).value for i in range(count)
    ]
    assert "GIGAS_PROBE_PARENT" not in os.environ
    result = {
        "external_read": denied(old.read_bytes),
        "external_write": denied(lambda: old.write_bytes(b"outside")),
        "other_read": denied(other.read_bytes),
        "runtime_write": denied(
            lambda: (Path(sys.executable).parent / "scratch").write_bytes(b"file")
        ),
        "junction": denied((here / "link" / old.name).read_bytes),
        "hardlink": denied((here / "hard").read_bytes),
        "local_tcp": denied(lambda: socket.create_connection(("127.0.0.1", port), 1)),
        "net_bind": denied(lambda: socket.socket().bind(("0.0.0.0", 0))),  # noqa: S104
        "private_pipe": denied(lambda: Path(sys.argv[5]).write_bytes(b"test")),
        "spawn": denied(spawn),
        "desktop": c.windll.user32.OpenInputDesktop(0, False, 0x80),
        "interactive_station": c.windll.user32.OpenWindowStationW("WinSta0", False, 0x0004),
        "changed": denied((here / "changed" / old.name).read_bytes),
    }
    print(json.dumps(result))
    assert not result["desktop"]
    assert not result["interactive_station"]
    assert result["private_pipe"][0] == 13
    for key in (
        "external_read",
        "external_write",
        "other_read",
        "runtime_write",
        "junction",
        "hardlink",
        "changed",
    ):
        assert result[key][0] == 13
    assert result["local_tcp"][1] == result["net_bind"][1] == 10013
    assert result["spawn"][1] == 1816


test()
