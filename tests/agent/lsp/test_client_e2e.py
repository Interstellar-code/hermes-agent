"""End-to-end client tests against the in-process mock LSP server.

Spins up :file:`_mock_lsp_server.py` as an actual subprocess, drives
it through real LSP traffic, and asserts diagnostic flow.  This is
the closest thing we have to integration coverage without requiring
pyright/gopls/etc. to be installed in CI.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.lsp import client as lsp_client
from agent.lsp.client import _STREAM_LIMIT, LSPClient
from agent.lsp.protocol import LSPProtocolError, LSPRequestError


MOCK_SERVER = str(Path(__file__).parent / "_mock_lsp_server.py")


def _client(workspace: Path, script: str = "clean", **extra_env: str) -> LSPClient:
    env = {"MOCK_LSP_SCRIPT": script, "PYTHONPATH": os.environ.get("PYTHONPATH", ""), **extra_env}
    return LSPClient(
        server_id=f"mock-{script}",
        workspace_root=str(workspace),
        command=[sys.executable, MOCK_SERVER],
        env=env,
        cwd=str(workspace),
    )


@pytest.mark.asyncio
async def test_client_lifecycle_clean(tmp_path: Path):
    """Full lifecycle: spawn, initialize, open, get clean diagnostics, shutdown."""
    f = tmp_path / "x.py"
    f.write_text("print('hi')\n", encoding="utf-8")

    client = _client(tmp_path, "clean")
    await client.start()
    try:
        assert client.is_running
        version = await client.open_file(str(f), language_id="python")
        assert version == 0
        await client.wait_for_diagnostics(str(f), version, mode="document")
        diags = client.diagnostics_for(str(f))
        assert diags == []
    finally:
        await client.shutdown()
    assert not client.is_running



@pytest.mark.asyncio
@pytest.mark.parametrize("interruption", ["none", "protocol_error", "cancel_protocol", "cancel_cleanup", "broken"])
@pytest.mark.parametrize("graceful", [True, False])
async def test_shutdown_keeps_pre_kill_grace(tmp_path, monkeypatch, interruption, graceful):
    """Detached/broken clients still get bounded grace; cancellation must finish reaping."""
    client = _client(tmp_path)
    request_started = asyncio.Event()
    wait_started = asyncio.Event()
    finish_grace = asyncio.Event()
    exited = asyncio.Event()
    calls = []
    proc = SimpleNamespace(pid=12345, returncode=None)

    async def wait():
        calls.append("wait")
        if proc.returncode is None:
            assert not reader.done(), "stdout drain stopped before the grace period"
            assert not stderr.done(), "stderr drain stopped before the grace period"
        wait_started.set()
        if proc.returncode is None:
            await finish_grace.wait()
            if not graceful:
                raise TimeoutError
        await exited.wait()
        return proc.returncode

    def kill_tree(pid):
        assert pid == proc.pid
        calls.append("kill")
        proc.returncode = -9
        # kill_process_tree runs in a worker thread.
        loop.call_soon_threadsafe(exited.set)
        return True

    async def request(method, params):
        assert method == "shutdown"
        request_started.set()
        if interruption == "cancel_protocol":
            await asyncio.Event().wait()
        if interruption == "protocol_error":
            raise LSPProtocolError("connection closed")

    async def notify(method, params):
        calls.append(method)

    loop = asyncio.get_running_loop()
    stderr = asyncio.create_task(asyncio.Event().wait())
    reader = asyncio.create_task(asyncio.Event().wait())
    proc.stdin = SimpleNamespace(is_closing=lambda: False)
    proc.wait = wait
    monkeypatch.setattr(client, "_proc", proc)
    client._reader_task = reader
    client._stderr_task = stderr
    client._state = "error" if interruption == "broken" else "running"
    monkeypatch.setattr(client, "_send_request", request)
    import psutil
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(children=lambda **kw: []))
    monkeypatch.setattr(client, "_send_notification", notify)
    monkeypatch.setattr(lsp_client, "SHUTDOWN_GRACE", 10)
    monkeypatch.setattr("agent.deadline.kill_process_tree", kill_tree)
    monkeypatch.setattr(lsp_client, "stop_owned_group_survivors", lambda pid, **kw: calls.append("survivors"))
    monkeypatch.setattr(lsp_client, "release_process_group_once_empty", lambda *a, **kw: calls.append("release"))
    shutdown = asyncio.create_task(client.shutdown())
    try:
        if interruption == "cancel_protocol":
            await asyncio.wait_for(request_started.wait(), timeout=5)
            shutdown.cancel()
        await asyncio.wait_for(wait_started.wait(), timeout=5)
        if interruption == "cancel_cleanup":
            shutdown.cancel()
        if graceful:
            proc.returncode = 0
            exited.set()
        finish_grace.set()
        if interruption.startswith("cancel_"):
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(shutdown, timeout=5)
        else:
            await asyncio.wait_for(shutdown, timeout=5)
        assert client.state == "stopped"
        assert not client.is_running
        assert proc.returncode == (0 if graceful else -9)
        assert calls.count("kill") == (0 if graceful else 1)
        if not graceful:
            assert calls.index("wait") < calls.index("kill")
        assert calls[-1] == ("survivors" if graceful else "release")
        # A repeated shutdown must neither signal nor re-open the detached process.
        before = list(calls)
        await client.shutdown()
        assert calls == before
    finally:
        finish_grace.set()
        exited.set()
        shutdown.cancel()
        await asyncio.gather(shutdown, reader, stderr, return_exceptions=True)


@pytest.mark.platforms("posix")
@pytest.mark.live_system_guard_bypass  # the worker reparents when its launcher exits
@pytest.mark.asyncio
async def test_shutdown_reaps_workers_after_launcher_exits_during_grace(tmp_path, monkeypatch):
    import signal

    import psutil

    from hermes_cli import process_identity
    from tests.waiting import async_wait_until

    worker_file = tmp_path / "worker.pid"
    script = (
        "import subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-c', "
        "'import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.pause()'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True); "
        "open(sys.argv[1], 'w').write(str(p.pid)); sys.stdin.buffer.read(1)"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", script, str(worker_file), stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True,
    )
    process_identity.own_process_groups([proc.pid])
    client = _client(tmp_path)
    client._proc = proc
    client._state = "error"
    wait = proc.wait

    async def exit_during_wait():
        assert proc.stdin is not None
        proc.stdin.write(b"x")
        await proc.stdin.drain()
        return await wait()

    monkeypatch.setattr(proc, "wait", exit_during_wait)
    worker = None
    try:
        await async_wait_until(lambda: worker_file.exists() and worker_file.read_text(), timeout=5)
        worker = psutil.Process(int(worker_file.read_text()))
        await asyncio.wait_for(client.shutdown(), timeout=5)
        assert proc.returncode == 0
        await async_wait_until(
            lambda: not worker.is_running() or worker.status() == psutil.STATUS_ZOMBIE, timeout=5,
        )
        assert client.state == "stopped"
    finally:
        if worker is not None:
            with contextlib.suppress(psutil.NoSuchProcess):
                worker.kill()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await wait()
        process_identity.release_process_group_once_empty(proc.pid, timeout=0)


@pytest.mark.platforms("posix")
@pytest.mark.live_system_guard_bypass  # the worker reparents when its intermediate parent exits
@pytest.mark.asyncio
async def test_shutdown_reaps_reparented_worker_while_launcher_lives(tmp_path, monkeypatch):
    import signal
    import psutil
    from hermes_cli import process_identity
    from tests.waiting import async_wait_until

    worker_file = tmp_path / "worker.pid"
    gate = tmp_path / "exit-parent"
    intermediate = (
        "import os, subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True); "
        "open(sys.argv[1], 'w').write(str(p.pid)); "
        "\nwhile not os.path.exists(sys.argv[2]):\n import time; time.sleep(0.01)\n"
    )
    launcher = (
        "import subprocess, sys; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2], sys.argv[3]], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "sys.stdin.buffer.read(1)"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", launcher, intermediate, str(worker_file), str(gate),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True,
    )
    process_identity.own_process_groups([proc.pid])
    client = _client(tmp_path)
    client._proc = proc
    client._state = "error"
    original_wait = proc.wait
    worker = None

    async def wait_for_reparent():
        monkeypatch.setattr(proc, "wait", original_wait)
        gate.touch()
        await async_wait_until(lambda: worker.ppid() != intermediate_pid, timeout=5)
        raise TimeoutError

    try:
        await async_wait_until(lambda: worker_file.exists() and worker_file.read_text(), timeout=5)
        worker = psutil.Process(int(worker_file.read_text()))
        intermediate_pid = worker.ppid()
        monkeypatch.setattr(proc, "wait", wait_for_reparent)
        monkeypatch.setattr(lsp_client, "SHUTDOWN_GRACE", 0.2)
        await asyncio.wait_for(client.shutdown(), timeout=10)
        await async_wait_until(lambda: not worker.is_running() or worker.status() == psutil.STATUS_ZOMBIE, timeout=5)
        await asyncio.wait_for(original_wait(), timeout=5)
    finally:
        if worker is not None:
            with contextlib.suppress(psutil.NoSuchProcess):
                worker.kill()
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        await original_wait()
        process_identity.release_process_group_once_empty(proc.pid, timeout=0)


@pytest.mark.asyncio
async def test_shutdown_drains_output_until_server_exits(tmp_path, monkeypatch):
    """A server flushing more than stream capacity on exit must not be forcibly killed."""
    script = (
        "import runpy, sys\n"
        "ns = runpy.run_path(sys.argv[1])\n"
        "read = ns['main'].__globals__['read_message']\n"
        "def read_and_flush():\n"
        "    msg = read()\n"
        "    if msg and msg.get('method') == 'exit':\n"
        "        for _ in range(1024):\n"
        "            sys.stderr.write('x' * 1024 + '\\n')\n"
        "            sys.stderr.flush()\n"
        "            ns['write_message']({'jsonrpc': '2.0', 'method': 'flush', 'params': 'x' * 1024})\n"
        "    return msg\n"
        "ns['main'].__globals__['read_message'] = read_and_flush\n"
        "raise SystemExit(ns['main']())\n"
    )
    monkeypatch.setattr(lsp_client, "_STREAM_LIMIT", 4096)
    monkeypatch.setattr(lsp_client, "SHUTDOWN_GRACE", 5)
    client = LSPClient(server_id="flush", workspace_root=str(tmp_path),
                       command=[sys.executable, "-c", script, MOCK_SERVER])
    await client.start()
    proc = client._proc
    assert proc is not None
    try:
        await asyncio.wait_for(client.shutdown(), timeout=10)
        assert proc.returncode == 0
        assert client.state == "stopped"
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_client_receives_published_errors(tmp_path: Path):
    f = tmp_path / "x.py"
    f.write_text("print('hi')\n", encoding="utf-8")

    client = _client(tmp_path, "errors")
    await client.start()
    try:
        version = await client.open_file(str(f), language_id="python")
        await client.wait_for_diagnostics(str(f), version, mode="document")
        diags = client.diagnostics_for(str(f))
        assert len(diags) == 1
        d = diags[0]
        assert d["severity"] == 1
        assert d["code"] == "MOCK001"
        assert d["source"] == "mock-lsp"
        assert "synthetic error" in d["message"]
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_abandoned_request_is_cancelled_and_its_late_answer_is_dropped(tmp_path: Path):
    """A timed-out request sends ``$/cancelRequest`` for its id; the server's late answer to
    that id must not crash the reader or resolve the next request.  An abandoned ``shutdown``
    sends no cancel."""
    f = tmp_path / "x.py"
    f.write_text("print('hi')\n", encoding="utf-8")
    trace = tmp_path / "cancel-trace.txt"
    client = _client(tmp_path, "late_pull", MOCK_LSP_TRACE=str(trace))
    await client.start()
    try:
        await client.open_file(str(f), language_id="python")
        params = {"textDocument": {"uri": f.as_uri()}}
        abandoned_id = client._next_id
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(client._send_request("textDocument/diagnostic", params), timeout=0.5)

        # The mock answers requests in order, so by the time this one returns the cancel was
        # recorded and the late answer for the abandoned id was already read and dropped.
        with pytest.raises(LSPRequestError) as excinfo:
            await asyncio.wait_for(client._send_request("workspace/unknownProbe", {}), timeout=10)

        assert excinfo.value.code == -32601
        assert trace.read_text(encoding="utf-8").split() == [str(abandoned_id)]
        assert client.state != "error"
        assert client._pending == {}

        # The mock never answers ``shutdown``: after it the spec allows only ``exit``, so the
        # abandoned shutdown request must not be cancelled.
        await client.shutdown()
        assert trace.read_text(encoding="utf-8").split() == [str(abandoned_id)]
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_aborted_start_reports_exit_status_and_stderr_tail(tmp_path: Path):
    """A server that dies mid-initialize must not fail as an opaque protocol error.

    A Node language server that exhausts its heap aborts (SIGABRT) before answering
    ``initialize``; the failure the caller logs should carry the exit status and the
    stderr trace instead of a bare JSON-RPC error text.
    """
    client = _client(tmp_path, "oom_abort")

    with pytest.raises(LSPProtocolError) as excinfo:
        await client.start()

    assert client.state == "error"
    assert client._proc is None
    message = str(excinfo.value)
    # negative returncode rendered as a signal, not a bare code
    assert "signal" in message
    # stderr tail reached the failure report
    assert "JavaScript heap out of memory" in message
    await client.shutdown()


@pytest.mark.asyncio
async def test_initialize_error_response_keeps_its_exception_type(tmp_path: Path):
    """A JSON-RPC error to ``initialize`` must surface as the LSPRequestError the server sent,
    with the exit details appended -- not as a TypeError from re-instantiating an exception
    class whose constructor is not ``(message)``."""
    client = _client(tmp_path, "init_error")

    with pytest.raises(LSPRequestError) as excinfo:
        await client.start()

    assert excinfo.value.code == -32602
    message = str(excinfo.value)
    assert "bad init" in message
    assert "server exited" in message
    await client.shutdown()




@pytest.mark.asyncio
async def test_reader_exit_at_end_of_initialization_retires_client(tmp_path: Path):
    client = _client(tmp_path, "crash")

    try:
        await client.start()
    except LSPProtocolError:
        pass
    else:
        reader_task = client._reader_task
        if reader_task is not None:
            await asyncio.wait_for(asyncio.shield(reader_task), timeout=3.0)

    assert client.state == "error"
    assert not client.is_running
    assert client._proc is None
    await client.shutdown()


@pytest.mark.asyncio
async def test_cancelled_start_terminates_spawned_server(tmp_path: Path):
    """An outer startup budget may cancel initialize before the manager registers the client."""
    client = _client(tmp_path, "slow")
    start = asyncio.create_task(client.start())
    while client._proc is None:
        await asyncio.sleep(0)
    proc = client._proc

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(start, timeout=0.05)

    assert proc is not None
    await asyncio.wait_for(proc.wait(), timeout=3.0)
    assert client.state == "error"
    assert client._proc is None


@pytest.mark.platforms("linux")
@pytest.mark.asyncio
async def test_cancelled_start_hard_kills_sigterm_ignoring_descendant(tmp_path: Path):
    """A launcher exiting on SIGTERM must not let an ignoring server child escape cleanup."""
    import psutil

    child_pid_file = tmp_path / "child.pid"
    client = _client(tmp_path, "slow_tree")
    assert client._env is not None
    client._env["MOCK_LSP_CHILD_PID"] = str(child_pid_file)
    start = asyncio.create_task(client.start())
    child = None
    try:
        # Generous deadlines: CI runners under load took >3 s here (PR-blocking flake).
        ready_deadline = asyncio.get_running_loop().time() + 15.0
        while not child_pid_file.exists():
            assert asyncio.get_running_loop().time() < ready_deadline
            await asyncio.sleep(0.01)
        child = psutil.Process(int(child_pid_file.read_text(encoding="utf-8")))

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(start, timeout=0.05)

        deadline = asyncio.get_running_loop().time() + 15.0
        while child.is_running() and child.status() != psutil.STATUS_ZOMBIE:
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(0.01)
        assert client.state == "error"
        assert client._proc is None
    finally:
        if not start.done():
            start.cancel()
            await asyncio.gather(start, return_exceptions=True)
        if child is not None:
            # The descendant can exit between a liveness check and the signal; killing a gone process is fine.
            with contextlib.suppress(psutil.NoSuchProcess):
                child.kill()


@pytest.mark.asyncio
@pytest.mark.parametrize("script", ["clean_eof", "malformed_frame"])
async def test_reader_failure_retires_client_and_rejects_later_work(
    tmp_path: Path, script: str
):
    f = tmp_path / "x.py"
    f.write_text("print('hi')\n", encoding="utf-8")

    client = _client(tmp_path, script)
    await client.start()
    proc = client._proc
    reader_task = client._reader_task
    assert proc is not None
    assert reader_task is not None
    try:
        version = await client.open_file(str(f), language_id="python")
        await asyncio.wait_for(asyncio.shield(reader_task), timeout=3.0)

        assert not client.is_running
        await asyncio.wait_for(proc.wait(), timeout=3.0)
        with pytest.raises(LSPProtocolError):
            await asyncio.wait_for(
                client.wait_for_diagnostics(str(f), version, timeout=3.0),
                timeout=0.5,
            )
        with pytest.raises(LSPProtocolError):
            await asyncio.wait_for(
                client.open_file(str(f), language_id="python"),
                timeout=0.5,
            )
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_shutdown_never_signals_a_server_that_honours_exit(tmp_path: Path):
    """A server that exits on the protocol ``exit`` must not be SIGTERMed on top of it (#72944:
    on Darwin the reaped PID can already belong to another process)."""
    client = _client(tmp_path, "clean")
    await client.start()
    proc = client._proc
    assert proc is not None
    signals: list[str] = []
    real_terminate, real_kill = proc.terminate, proc.kill
    proc.terminate = lambda: (signals.append("terminate"), real_terminate())  # type: ignore[method-assign]
    proc.kill = lambda: (signals.append("kill"), real_kill())  # type: ignore[method-assign]

    await client.shutdown()

    assert signals == []
    assert proc.returncode == 0


@pytest.mark.asyncio
async def test_docs_cache_is_lru_bounded_and_reopens_evicted(tmp_path: Path, monkeypatch):
    """`_docs` never exceeds MAX_TRACKED_FILES; an evicted file is didClose'd and re-didOpen'ed
    (version 0) with diagnostics flowing again, so the cap is invisible to callers."""
    import agent.lsp.client as client_mod

    monkeypatch.setattr(client_mod, "MAX_TRACKED_FILES", 3)
    files = [tmp_path / f"f{i}.py" for i in range(5)]
    for f in files:
        f.write_text("print('hi')\n", encoding="utf-8")

    client = _client(tmp_path, "errors")
    real_send = client._send_notification
    sent: list = []

    async def _spy(method, params):
        sent.append((method, params))
        await real_send(method, params)

    monkeypatch.setattr(client, "_send_notification", _spy)
    await client.start()
    try:
        for f in files:
            await client.open_file(str(f), language_id="python")
        assert len(client._docs) == 3
        assert str(files[0]) not in client._docs  # least recently touched went first
        # The server releases its mirror too: every evicted doc got a didClose on the wire.
        closed = [p["textDocument"]["uri"] for m, p in sent if m == "textDocument/didClose"]
        assert closed == [client_mod.file_uri(str(files[0])), client_mod.file_uri(str(files[1]))]
        version = await client.open_file(str(files[0]), language_id="python")
        assert version == 0  # fresh didOpen, not a didChange against dropped state
        assert len(client._docs) == 3
        await client.wait_for_diagnostics(str(files[0]), version, mode="document")
        assert client.diagnostics_for(str(files[0]))
    finally:
        await client.shutdown()


@pytest.mark.asyncio
async def test_client_handles_large_stderr_line(tmp_path: Path):
    """LSP stderr drain must not crash or deadlock when the server emits a line
    larger than asyncio's old 64 KiB default StreamReader limit."""
    f = tmp_path / "x.py"
    f.write_text("print('hi')\n", encoding="utf-8")

    client = _client(tmp_path, "large_stderr")
    await client.start()
    try:
        assert client.is_running
        version = await client.open_file(str(f), language_id="python")
        await client.wait_for_diagnostics(str(f), version, mode="document")
        diags = client.diagnostics_for(str(f))
        assert diags == []
    finally:
        await client.shutdown()
    assert not client.is_running


@pytest.mark.asyncio
async def test_client_handles_stderr_line_over_stream_limit(tmp_path: Path):
    """An over-limit stderr line must not terminate the drain task."""
    f = tmp_path / "x.py"
    f.write_text("print('hi')\n", encoding="utf-8")

    client = _client(tmp_path, "oversized_stderr", MOCK_LSP_STDERR_BYTES=str(_STREAM_LIMIT + 1))
    await client.start()
    try:
        assert client.is_running
        version = await client.open_file(str(f), language_id="python")
        await client.wait_for_diagnostics(str(f), version, mode="document")
        assert client.diagnostics_for(str(f)) == []
    finally:
        await client.shutdown()
    assert not client.is_running
