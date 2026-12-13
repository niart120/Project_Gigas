"""Minimal synchronous binding for Microsoft MXC 1.2.0's C streaming ABI."""

import ctypes as c
import hashlib
import json
from functools import cache
from pathlib import Path

from gigas.macro._runtime import policy, require_supported

_DIGEST = "35f0f151b90c53b5a64bf250c7449b6691bcb3c77ccf879fba828f2a9aae65c8"


@cache
def _library() -> c.CDLL:
    path = Path(__file__).with_name("mxc") / "mxc_ffi.dll"
    if hashlib.sha256(path.read_bytes()).hexdigest() != _DIGEST:
        message = "MXCライブラリの検証に失敗しました"
        raise OSError(message)
    dll = c.CDLL(str(path))
    p, i, z = c.c_void_p, c.c_int, c.c_size_t
    for name, result, params in [
        ("probe_request_json", p, [c.c_char_p]),
        ("string_free", None, [p]),
        ("spawn_json", i, [c.c_char_p, i, p, p]),
        ("error_detail_free", None, [p]),
        ("sandbox_take_stdin", p, [p]),
        ("sandbox_take_stdout", p, [p]),
        ("sandbox_take_stderr", p, [p]),
        ("stream_read", i, [p, p, z, p]),
        ("stream_write", i, [p, p, z, p]),
        ("stream_flush", i, [p]),
        ("sandbox_kill", i, [p]),
        ("sandbox_wait", i, [p, p, p]),
        ("sandbox_free", None, [p]),
        ("read_stream_free", None, [p]),
        ("write_stream_free", None, [p]),
    ]:
        fn = getattr(dll, "mxc_" + name)
        fn.argtypes = params
        fn.restype = result
    return dll


def probe(project: Path) -> bytes:
    """Reject unsupported requests before spawning a process or exposing MCP."""
    request = policy(project)
    dll = _library()
    result = dll.mxc_probe_request_json(request)
    if not result:
        message = "MXCの実行条件を確認できません"
        raise OSError(message)
    try:
        require_supported(json.loads(c.string_at(result)))
    finally:
        dll.mxc_string_free(result)
    return request


class Process:
    """Own one sandbox and its three streams until all readers and writers exit."""

    def __init__(self, project: Path) -> None:
        request = probe(project)
        dll = self.dll = _library()
        self.handle = c.c_void_p()
        # MxcErrorDetail is five owned nullable UTF-8 strings in the pinned ABI.
        detail = (c.c_void_p * 5)()
        status = dll.mxc_spawn_json(request, 0, c.byref(self.handle), detail)
        if status:
            try:
                message = (
                    c.string_at(detail[0]).decode("utf-8", "replace")
                    if detail[0]
                    else f"MXC error {status}"
                )
                raise OSError(message)
            finally:
                dll.mxc_error_detail_free(detail)
        self.stdin = dll.mxc_sandbox_take_stdin(self.handle)
        self.stdout = dll.mxc_sandbox_take_stdout(self.handle)
        self.stderr = dll.mxc_sandbox_take_stderr(self.handle)
        if not (self.stdin and self.stdout and self.stderr):
            try:
                self.stop()
            finally:
                self.free()
            message = "MXCの通信路を取得できません"
            raise OSError(message)

    def read(self, *, stderr: bool = False) -> bytes:
        buf = c.create_string_buffer(65536)
        n = c.c_size_t()
        stream = self.stderr if stderr else self.stdout
        if self.dll.mxc_stream_read(stream, buf, len(buf), c.byref(n)):
            return b""
        return buf.raw[: n.value]

    def write(self, data: bytes) -> None:
        n = c.c_size_t()
        if (
            self.dll.mxc_stream_write(self.stdin, data, len(data), c.byref(n))
            or n.value != len(data)
            or self.dll.mxc_stream_flush(self.stdin)
        ):
            raise BrokenPipeError

    def stop(self) -> None:
        self.dll.mxc_sandbox_kill(self.handle)
        code, expired = c.c_int(), c.c_int()
        if self.dll.mxc_sandbox_wait(self.handle, c.byref(code), c.byref(expired)):
            message = "マクロの終了を確認できません"
            raise OSError(message)

    def free(self) -> None:
        if self.stdin:
            self.dll.mxc_write_stream_free(self.stdin)
        for stream in (self.stdout, self.stderr):
            if stream:
                self.dll.mxc_read_stream_free(stream)
        self.dll.mxc_sandbox_free(self.handle)
