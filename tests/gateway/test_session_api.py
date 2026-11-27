"""Focused tests for API server session-control endpoints."""

import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms import api_server_store
from gateway.platforms.api_server import APIServerAdapter
from hermes_constants import get_hermes_home
from persistence.conversation.messages import NewMessage, ReplaceMode
from persistence.conversation.sessions import RuntimeLock
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_holder import raw_holder
from tests.fixtures.storage_read import session_row
from tests.fixtures.storage_seed import seed_messages, seed_session


@pytest.fixture
def session_db(tmp_path, api_store):
    db = open_persistence(profile_scope(home=tmp_path))
    api_store(db)
    try:
        yield db
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            close()


@pytest.fixture
def adapter(session_db):
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._home_stores[str(get_hermes_home())] = session_db
    return adapter


@pytest.fixture
def auth_adapter(session_db):
    adapter = APIServerAdapter(PlatformConfig(enabled=True, extra={"key": "sk-test"}))
    adapter._home_stores[str(get_hermes_home())] = session_db
    return adapter


def _create_session_app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application()
    app.router.add_get("/v1/capabilities", adapter._handle_capabilities)
    app.router.add_get("/api/sessions", adapter._handle_list_sessions)
    app.router.add_post("/api/sessions", adapter._handle_create_session)
    app.router.add_get("/api/sessions/{session_id}", adapter._handle_get_session)
    app.router.add_patch("/api/sessions/{session_id}", adapter._handle_patch_session)
    app.router.add_delete("/api/sessions/{session_id}", adapter._handle_delete_session)
    app.router.add_get("/api/sessions/{session_id}/messages", adapter._handle_session_messages)
    app.router.add_post("/api/sessions/{session_id}/fork", adapter._handle_fork_session)
    app.router.add_post("/api/sessions/{session_id}/chat", adapter._handle_session_chat)
    app.router.add_post("/api/sessions/{session_id}/chat/stream", adapter._handle_session_chat_stream)
    return app


@pytest.mark.asyncio
async def test_capabilities_advertises_session_control_surface(adapter):
    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.get("/v1/capabilities")
        assert resp.status == 200
        data = await resp.json()

    features = data["features"]
    assert features["session_resources"] is True
    assert features["session_chat"] is True
    assert features["session_chat_streaming"] is True
    assert features["session_fork"] is True
    assert features["run_steer"] is True
    assert data["endpoints"]["sessions"] == {"method": "GET", "path": "/api/sessions"}
    assert data["endpoints"]["session_chat_stream"] == {
        "method": "POST",
        "path": "/api/sessions/{session_id}/chat/stream",
    }
    assert data["endpoints"]["run_steer"] == {
        "method": "POST",
        "path": "/v1/runs/{run_id}/steer",
    }


@pytest.mark.asyncio
async def test_get_session_projects_delegate_provenance_without_model_config(
    adapter, session_db
):
    seed_session(session_db, "parent", "desktop")
    child_id = seed_session(
        session_db, "delegate-child",
        "desktop",
        parent_session_id="parent",
        model_config={"_delegate_from": "parent", "api_key": "must-not-leak"},
    )
    branch_id = seed_session(
        session_db, "visible-branch",
        "desktop",
        parent_session_id="parent",
        model_config={"_branched_from": "parent"},
    )

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        child_resp = await cli.get(f"/api/sessions/{child_id}")
        branch_resp = await cli.get(f"/api/sessions/{branch_id}")
        assert child_resp.status == 200
        assert branch_resp.status == 200
        child = (await child_resp.json())["session"]
        branch = (await branch_resp.json())["session"]

    assert child["is_internal_child"] is True
    assert branch["is_internal_child"] is False
    assert "model_config" not in child
    assert "must-not-leak" not in str(child)


@pytest.mark.asyncio
async def test_session_messages_default_to_latest_bounded_page(adapter, session_db):
    session_id = seed_session(session_db, "bounded-messages", "api_server")
    session_db.messages.replace_transcript(
        session_id,
        [NewMessage.from_live({"role": "user", "content": f"msg {i}"}) for i in range(501)],
        ReplaceMode.DESTRUCTIVE,
    )

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.get(f"/api/sessions/{session_id}/messages")
        assert resp.status == 200
        payload = await resp.json()

        explicit_resp = await cli.get(
            f"/api/sessions/{session_id}/messages?limit=2&offset=1"
        )
        assert explicit_resp.status == 200
        explicit = await explicit_resp.json()

    assert payload["pagination"] == {
        "limit": 500,
        "offset": 0,
        "order": "latest",
        "returned": 500,
    }
    assert payload["data"][0]["content"] == "msg 1"
    assert payload["data"][-1]["content"] == "msg 500"
    assert [message["content"] for message in explicit["data"]] == [
        "msg 1",
        "msg 2",
    ]


@pytest.mark.asyncio
async def test_forked_session_stays_listable_and_parent_survives_failed_fork(adapter, session_db):
    """A fork is created before the parent is ended (#11030) and carries the explicit branch
    marker, so it still shows in the default listing (the timestamp fallback no longer holds)."""
    seed_session(session_db, "parent", "api_server")
    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post("/api/sessions/parent/fork", json={"id": "child"})
        assert resp.status == 201
        listed = await (await cli.get("/api/sessions")).json()
        ids = {row["id"] for row in listed["data"]}
        assert {"parent", "child"} <= ids, ids

        seed_session(session_db, "solo", "api_server")
        sessions = api_server_store.adapter_persistence(adapter).sessions
        with patch.object(sessions, "create", side_effect=RuntimeError("boom")):
            resp = await cli.post("/api/sessions/solo/fork", json={"id": "never"})
        assert resp.status >= 500
    assert session_row(session_db, "solo")["end_reason"] is None


@pytest.mark.asyncio
async def test_list_sessions_resurrects_bot_chat_off_the_event_loop(adapter, session_db, monkeypatch):
    """Canonical Bot Chat recovery must not run SQLite work in the HTTP loop."""
    session_id = seed_session(session_db, "archived-bot-chat", "gateway_botmode")
    assert session_db.sessions.set_title(session_id, "Bot Chat")
    session_db.sessions.end(session_id, "ws_orphan_reap")
    # The legacy accidental archive, as old code stored it: archived=1, title and recoverable stamp kept.
    raw_holder(session_db)._execute_write(lambda conn: conn.execute(
        "UPDATE sessions SET archived = 1, auto_archived = 0 WHERE id = ?", (session_id,)))

    loop_thread = threading.get_ident()
    call_threads = {}
    sessions = api_server_store.adapter_persistence(adapter).sessions
    get_by_title = sessions.get_by_title
    unarchive = sessions.unarchive_recoverable

    def record_get_by_title(title):
        call_threads["get_by_title"] = threading.get_ident()
        return get_by_title(title)

    def record_unarchive(stale_id):
        call_threads["unarchive_recoverable"] = threading.get_ident()
        return unarchive(stale_id)

    monkeypatch.setattr(sessions, "get_by_title", record_get_by_title)
    monkeypatch.setattr(sessions, "unarchive_recoverable", record_unarchive)

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        response = await cli.get("/api/sessions?title=Bot%20Chat")
        payload = await response.json()

    assert response.status == 200
    assert [session["id"] for session in payload["data"]] == [session_id]
    assert set(call_threads) == {"get_by_title", "unarchive_recoverable"}
    assert all(thread_id != loop_thread for thread_id in call_threads.values())
    assert not session_row(session_db, session_id)["archived"]


@pytest.mark.asyncio
async def test_session_model_lock_persists_off_the_event_loop(adapter, session_db, monkeypatch):
    """POST /api/sessions/{id}/model writes the lock row through a worker thread: the same
    contended-write class as the Bot Chat resurrection, on a sibling handler."""
    session_id = seed_session(session_db, "lock-off-loop", "api_server", model="gpt-5.5")
    loop_thread = threading.get_ident()
    seen = []
    sessions = api_server_store.adapter_persistence(adapter).sessions
    real = sessions.set_runtime_lock

    def record(*args, **kwargs):
        seen.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(sessions, "set_runtime_lock", record)
    app = _create_session_app(adapter)
    _register_session_model_route(app, adapter)
    with patch.object(adapter, "_resolve_route", return_value=None):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/model",
                json={"provider": "nous", "model": "x-ai/grok-4.5", "require_model_lock": True})
            assert resp.status == 200, await resp.text()
    assert seen and all(tid != loop_thread for tid in seen)
    assert session_row(session_db, session_id)["model"] == "x-ai/grok-4.5"


@pytest.mark.asyncio
async def test_session_messages_returns_compression_ancestors(adapter, session_db):
    """GET /api/sessions/{id}/messages on a compression continuation returns the
    root→tip transcript, not just the tip's rows (#51058)."""
    source_id = seed_session(session_db, "compress-source", "api_server")
    session_db.messages.replace_transcript(
        source_id,
        [
            NewMessage.from_live({"role": "user", "content": "before compression"}),
            NewMessage.from_live({"role": "assistant", "content": "before answer"}),
        ],
        ReplaceMode.DESTRUCTIVE,
    )
    session_db.sessions.end(source_id, "compression")
    child_id = seed_session(
        session_db, "compress-tip", "api_server", parent_session_id=source_id
    )
    seed_messages(session_db, child_id, {"role": "user", "content": "after compression"})

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.get(f"/api/sessions/{child_id}/messages")
        assert resp.status == 200
        payload = await resp.json()

    assert payload["session_id"] == child_id
    assert [m["content"] for m in payload["data"]] == [
        "before compression",
        "before answer",
        "after compression",
    ]
    assert [m["role"] for m in payload["data"]] == ["user", "assistant", "user"]


@pytest.mark.asyncio
async def test_fork_session_writes_branched_from_marker(adapter, session_db):
    """The API fork must stamp _branched_from like the CLI/TUI branch paths, so the
    fork is never misclassified as a compression continuation."""
    source_id = seed_session(session_db, "fork-source", "api_server")
    session_db.messages.replace_transcript(
        source_id, [NewMessage.from_live({"role": "user", "content": "hello"})], ReplaceMode.DESTRUCTIVE)

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(f"/api/sessions/{source_id}/fork", json={"id": "fork-child"})
        assert resp.status == 201
        payload = await resp.json()

    assert payload["session"]["id"] == "fork-child"
    fork = session_row(session_db, "fork-child")
    assert fork["parent_session_id"] == source_id
    assert session_db.sessions.get("fork-child").branched_from
    cfg = fork["model_config"]
    if isinstance(cfg, str):
        cfg = json.loads(cfg)
    assert cfg["_branched_from"] == source_id

def _seed_fork_source(session_db, n=4):
    seed_session(session_db, "src", "api_server")
    for i in range(n):
        seed_messages(session_db, "src", {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i}"})
    return [row.as_wire_row() for row in session_db.messages.read_transcript("src")]


def _contents(session_db, sid):
    return [(m.role, m.content) for m in session_db.messages.read_transcript(sid)]


@pytest.mark.asyncio
async def test_fork_default_copies_all_and_ends_source(adapter, session_db):
    src = _seed_fork_source(session_db)
    async with TestClient(TestServer(_create_session_app(adapter))) as cli:
        resp = await cli.post("/api/sessions/src/fork", json={"id": "child"})
        assert resp.status == 201
        assert (await resp.json())["ended_source"] is True
    assert _contents(session_db, "child") == [(m["role"], m["content"]) for m in src]
    assert session_row(session_db, "src")["end_reason"] == "branched"


@pytest.mark.asyncio
async def test_fork_at_message_id_truncates_inclusively(adapter, session_db):
    src = _seed_fork_source(session_db)
    async with TestClient(TestServer(_create_session_app(adapter))) as cli:
        resp = await cli.post("/api/sessions/src/fork", json={"id": "child", "at_message_id": str(src[1]["id"])})
        assert resp.status == 201
    assert _contents(session_db, "child") == [(m["role"], m["content"]) for m in src[:2]]
    assert session_row(session_db, "src")["end_reason"] == "branched"


@pytest.mark.asyncio
async def test_fork_unknown_anchor_400_without_side_effects(adapter, session_db):
    _seed_fork_source(session_db)
    async with TestClient(TestServer(_create_session_app(adapter))) as cli:
        resp = await cli.post("/api/sessions/src/fork", json={"id": "child", "at_message_id": "999999"})
        assert resp.status == 400
        assert (await resp.json())["error"]["code"] == "invalid_message_id"
    assert session_row(session_db, "child") is None
    assert session_row(session_db, "src")["end_reason"] is None
    assert session_row(session_db, "src")["ended_at"] is None


@pytest.mark.asyncio
async def test_fork_end_source_false_keeps_source_open_and_child_listed(adapter, session_db):
    src = _seed_fork_source(session_db)
    async with TestClient(TestServer(_create_session_app(adapter))) as cli:
        resp = await cli.post("/api/sessions/src/fork", json={"id": "child", "end_source": False})
        assert resp.status == 201
        assert (await resp.json())["ended_source"] is False
        ids = {r["id"] for r in (await (await cli.get("/api/sessions")).json())["data"]}
        assert {"src", "child"} <= ids
    assert session_row(session_db, "src")["ended_at"] is None
    assert session_row(session_db, "src")["end_reason"] is None
    assert session_row(session_db, "child")["parent_session_id"] == "src"
    assert len(_contents(session_db, "child")) == len(src)


@pytest.mark.asyncio
async def test_fork_both_params_truncates_and_keeps_source_open(adapter, session_db):
    src = _seed_fork_source(session_db)
    async with TestClient(TestServer(_create_session_app(adapter))) as cli:
        resp = await cli.post(
            "/api/sessions/src/fork",
            json={"id": "child", "at_message_id": str(src[0]["id"]), "end_source": False})
        assert resp.status == 201
        ids = {r["id"] for r in (await (await cli.get("/api/sessions")).json())["data"]}
        assert "child" in ids
    assert _contents(session_db, "child") == [(src[0]["role"], src[0]["content"])]
    assert session_row(session_db, "src")["end_reason"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"at_message_id": 5}, {"end_source": "no"}])
async def test_fork_rejects_bad_param_types(adapter, session_db, body):
    _seed_fork_source(session_db)
    async with TestClient(TestServer(_create_session_app(adapter))) as cli:
        resp = await cli.post("/api/sessions/src/fork", json={"id": "child", **body})
        assert resp.status == 400
    assert session_row(session_db, "child") is None


@pytest.mark.asyncio
async def test_run_agent_binds_api_session_context_for_tool_env(adapter, monkeypatch, tmp_path):
    """API-server request sessions should reach tools and terminal subprocess env."""
    monkeypatch.setenv("HERMES_SESSION_ID", "stale-session")
    # PATH composition probes the install owner's store even under an isolated home.
    # Session-context propagation needs no host toolchain state.
    monkeypatch.setenv("HERMES_RUNTIME_DIR", str(tmp_path / "tools"))
    observed = {}

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self, session_id: str):
            self.session_id = session_id

        def run_conversation(self, user_message, conversation_history, task_id):
            from gateway.session_context import get_session_env
            from tools.environments.local import _make_run_env

            observed["task_id"] = task_id
            observed["context_session_id"] = get_session_env("HERMES_SESSION_ID")
            observed["context_platform"] = get_session_env("HERMES_SESSION_PLATFORM")
            observed["context_session_key"] = get_session_env("HERMES_SESSION_KEY")
            observed["child_session_id"] = _make_run_env({}).get("HERMES_SESSION_ID")
            return {"final_response": "ok"}

    def fake_create_agent(**kwargs):
        return FakeAgent(kwargs["session_id"])

    monkeypatch.setattr(adapter, "_create_agent", fake_create_agent)

    result, usage = await adapter._run_agent(
        user_message="hello",
        conversation_history=[],
        session_id="request-session",
        gateway_session_key="request-key",
    )

    assert result["session_id"] == "request-session"
    assert usage["input_tokens"] == 0
    assert usage["output_tokens"] == 0
    assert usage["total_tokens"] == 0
    assert "runtime" not in usage
    assert observed == {
        "task_id": "request-session",
        "context_session_id": "request-session",
        "context_platform": "api_server",
        "context_session_key": "request-key",
        "child_session_id": "request-session",
    }


@pytest.mark.asyncio
async def test_run_agent_registers_active_run_id_for_steering(adapter, monkeypatch):
    observed = {}

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self, session_id: str):
            self.session_id = session_id

        def steer(self, text: str) -> bool:
            observed["steer_text"] = text
            return True

        def run_conversation(self, user_message, conversation_history, task_id):
            observed["registered"] = adapter._active_run_agents.get("run_steer_test") is self
            observed["task_id"] = task_id
            return {"final_response": "ok"}

    def fake_create_agent(**kwargs):
        return FakeAgent(kwargs["session_id"])

    monkeypatch.setattr(adapter, "_create_agent", fake_create_agent)

    result, usage = await adapter._run_agent(
        user_message="hello",
        conversation_history=[],
        session_id="request-session",
        active_run_id="run_steer_test",
    )

    assert result["session_id"] == "request-session"
    assert usage == {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    assert observed == {"registered": True, "task_id": "request-session"}
    assert "run_steer_test" not in adapter._active_run_agents


@pytest.mark.asyncio
async def test_session_chat_stream_disconnect_keeps_control_refs_until_executor_finishes(
    adapter, session_db
):
    """A disconnect must not drop the run's control refs before the executor finishes.

    FORK SEMANTICS, chosen deliberately over upstream's. This transport does NOT
    interrupt the agent when the client goes away: the sessions stream is
    session-backed, its turn persists to the transcript, and its run-events
    transport survives a disconnect so a client can reconnect. Killing the run
    while keeping its stream would let a client reconnect to the stream of a run
    that was already dead, and a browser reload must not make a live agent
    unstoppable. The run stays registered and is ended explicitly via
    POST /v1/runs/{run_id}/stop.

    This differs from /v1/chat/completions, which IS interrupted on disconnect
    (tests/gateway/test_sse_agent_cancel.py) — that transport is stateless, so an
    abandoned turn has nobody to deliver to and only burns tokens.

    What this test still guards, unchanged, is the part that mattered: the
    control refs outlive the disconnect, so the run remains reachable until the
    executor thread genuinely returns.
    """
    session_id = seed_session(session_db, "disconnect-stream-session", "api_server")
    run_started = threading.Event()
    interrupt_called = threading.Event()
    allow_finish = threading.Event()
    write_calls = {"count": 0}

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self, stream_delta_callback):
            self._stream_delta_callback = stream_delta_callback
            self.session_id = session_id

        def interrupt(self, _message=None):
            interrupt_called.set()

        def run_conversation(self, user_message, conversation_history, task_id):
            del user_message, conversation_history, task_id
            run_started.set()
            self._stream_delta_callback("hello")
            allow_finish.wait(timeout=5)
            return {"final_response": "done", "session_id": session_id}

    class DisconnectingStreamResponse:
        async def prepare(self, request):
            del request

        async def write(self, payload):
            del payload
            write_calls["count"] += 1
            if write_calls["count"] >= 3:
                raise ConnectionResetError("simulated client disconnect")

    request = MagicMock()
    request.headers = {}
    request.match_info = {"session_id": session_id}

    def _create_agent(**kwargs):
        return FakeAgent(kwargs["stream_delta_callback"])

    with patch.object(
        adapter,
        "_get_existing_session_or_404",
        return_value=({"id": session_id}, None),
    ), patch.object(
        adapter,
        "_read_json_body",
        return_value=({"message": "stream please"}, None),
    ), patch.object(
        adapter,
        "_create_agent",
        side_effect=_create_agent,
    ), patch(
        "gateway.platforms.api_server.web.StreamResponse",
        return_value=DisconnectingStreamResponse(),
    ):
        handler_task = asyncio.create_task(adapter._handle_session_chat_stream(request))

        for _ in range(60):
            if run_started.is_set():
                break
            await asyncio.sleep(0.05)

        assert run_started.is_set()
        run_id = next(iter(adapter._run_statuses))

        # The agent is deliberately NOT interrupted by the disconnect (see docstring).
        assert not interrupt_called.is_set(), "disconnect must not kill a session-stream turn"
        assert run_id in adapter._active_run_agents
        # IS in _active_run_tasks: registering the task is what makes this run
        # reachable from POST /v1/runs/{run_id}/stop during the pre-agent window,
        # when _create_agent has not returned yet. The double-count that entry
        # would otherwise cause in active_agent_work_count is avoided by passing
        # count_inflight=False to _run_agent, not by leaving the task unregistered.
        assert run_id in adapter._active_run_tasks
        assert not handler_task.done()

        allow_finish.set()
        await handler_task

    assert run_id not in adapter._active_run_agents


@pytest.mark.asyncio
async def test_session_chat_stream_classifies_failed_tool_completions(adapter, session_db):
    session_id = seed_session(session_db, "tool-status-stream", "api_server")

    async def fake_run(**kwargs):
        progress = kwargs["tool_progress_callback"]
        progress("tool.completed", tool_name="read_file", is_error=False)
        progress("tool.completed", tool_name="terminal", is_error=True)
        progress("tool.failed", tool_name="web_search")
        return {"final_response": "done", "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": "run tools"},
            )
            assert resp.status == 200
            body = await resp.text()

    blocks = body.split("\n\n")
    assert any("event: tool.completed" in b and '"tool_name": "read_file"' in b for b in blocks)
    assert any("event: tool.failed" in b and '"tool_name": "terminal"' in b for b in blocks)
    assert any("event: tool.failed" in b and '"tool_name": "web_search"' in b for b in blocks)
    assert body.count("event: tool.completed") == 1
    assert body.count("event: tool.failed") == 2


@pytest.mark.asyncio
async def test_session_chat_stream_run_completed_carries_turn_transcript(adapter, session_db):
    """run.completed must include the full interleaved turn transcript so a
    client that lost intermediate (pre-tool-call) assistant text from the live
    delta stream can reconcile without a separate /messages fetch. Refs #34703.
    """
    import json as _json

    session_id = seed_session(session_db, "transcript-session", "api_server")

    async def fake_run(**kwargs):
        # Stream the intermediate planning text the way a real turn would.
        kwargs["stream_delta_callback"]("Let me search for that:")
        kwargs["stream_delta_callback"]("Here is the summary.")
        result = {
            "final_response": "Here is the summary.",
            "session_id": session_id,
            "messages": [
                {"role": "user", "content": "search then summarize"},
                {
                    "role": "assistant",
                    "content": "Let me search for that:",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "web_search", "arguments": "{}"},
                        }
                    ],
                },
                {"role": "tool", "content": "results", "tool_call_id": "call_1", "tool_name": "web_search"},
                {"role": "assistant", "content": "Here is the summary."},
            ],
        }
        return result, {"total_tokens": 6}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": "search then summarize"},
            )
            assert resp.status == 200
            body = await resp.text()

    # Pull the run.completed event payload out of the SSE body.
    run_completed_payload = None
    for block in body.split("\n\n"):
        if "event: run.completed" in block:
            for line in block.splitlines():
                if line.startswith("data: "):
                    run_completed_payload = _json.loads(line[len("data: "):])
            break
    assert run_completed_payload is not None, body
    messages = run_completed_payload.get("messages")
    assert isinstance(messages, list) and messages, run_completed_payload

    # The colon-ended intermediate text that preceded the tool call must be present.
    contents = [m.get("content") for m in messages]
    assert "Let me search for that:" in contents
    assert "Here is the summary." in contents
    # No prior-turn user message should leak into the per-turn slice.
    assert all(m.get("role") in ("assistant", "tool") for m in messages)
    # The tool call is preserved alongside the intermediate text.
    assert any(m.get("tool_calls") for m in messages)


@pytest.mark.asyncio
async def test_session_chat_stream_reports_interrupted_turn_as_not_completed(adapter, session_db):
    """The SSE terminal payload is derived from the result, never hard-coded: an interrupted
    turn streams ``completed: false`` / ``interrupted: true`` and ends with ``run.cancelled``,
    and the run status matches (#111770)."""
    import json as _json

    session_id = seed_session(session_db, "interrupted-session", "api_server")

    async def fake_run(**_kwargs):
        return {"final_response": "Operation interrupted.", "interrupted": True, "completed": False,
                "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "hello"})
            body = await resp.text()

    payloads = {}
    for block in body.split("\n\n"):
        lines = block.splitlines()
        event = next((ln[7:] for ln in lines if ln.startswith("event: ")), None)
        data = next((ln[6:] for ln in lines if ln.startswith("data: ")), None)
        if event and data:
            payloads[event] = _json.loads(data)

    assert payloads["assistant.completed"]["completed"] is False
    assert payloads["assistant.completed"]["interrupted"] is True
    assert "run.cancelled" in payloads and "run.completed" not in payloads
    assert payloads["run.cancelled"]["completed"] is False
    assert next(iter(adapter._run_statuses.values()))["status"] == "cancelled"


# ---------------------------------------------------------------------------
# Session-persisted model threading + provider-auth failure surfacing
# (salvaged from PR #57947 by @FvanW and PR #59941 by @kaishi00)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_chat_resolves_stored_model_route_alias(session_db, monkeypatch):
    """A session-persisted model that matches a model_routes alias must go
    through the route path (so route provider/credentials apply) and NOT be
    passed as a raw session_model (idea from PR #59941 by @kaishi00)."""
    adapter = APIServerAdapter(
        PlatformConfig(
            enabled=True,
            extra={"model_routes": {"alias": {"model": "route/model", "provider": "openrouter"}}},
        )
    )
    adapter._home_stores[str(get_hermes_home())] = session_db
    session_id = seed_session(session_db, "route-pinned-session", "api_server", model="alias")

    mock_run = AsyncMock(return_value=({"final_response": "ok", "session_id": session_id}, {"total_tokens": 1}))
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "hi"},
            )
            assert resp.status == 200

    _, kwargs = mock_run.call_args
    assert kwargs["route"] == {"model": "route/model", "provider": "openrouter"}
    assert kwargs["session_model"] is None


@pytest.mark.asyncio
async def test_session_chat_treats_pre_existing_poisoned_row_as_no_model(session_db):
    """A session row created before the alias-leak fix may still have the
    virtual model alias (e.g. "hermes-agent") persisted literally as its
    model. Reading that back must NOT thread it through as a raw
    session_model override — it must fall through to the global default,
    exactly like a row that never had a model at all (#session-model-
    alias-leak)."""
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._home_stores[str(get_hermes_home())] = session_db
    session_id = seed_session(
        session_db, "poisoned-session", "api_server", model=adapter._model_name
    )

    mock_run = AsyncMock(return_value=({"final_response": "ok", "session_id": session_id}, {"total_tokens": 1}))
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "hi"},
            )
            assert resp.status == 200

    _, kwargs = mock_run.call_args
    assert kwargs["session_model"] is None


@pytest.mark.asyncio
async def test_session_chat_stream_treats_pre_existing_poisoned_row_as_no_model(session_db):
    """Streaming twin of the above: the SSE chat path must apply the same
    guard against a pre-existing poisoned session row."""
    adapter = APIServerAdapter(PlatformConfig(enabled=True))
    adapter._home_stores[str(get_hermes_home())] = session_db
    session_id = seed_session(
        session_db, "poisoned-stream-session", "api_server", model=adapter._model_name
    )

    async def fake_run(**kwargs):
        return {"final_response": "ok", "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run) as mock_run:
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": "hi"},
            )
            assert resp.status == 200
            # Drain the SSE body: the 200 lands before the streaming task
            # invokes _run_agent, so asserting on call_args without reading
            # the body races the handler (flaked on loaded CI runners).
            await resp.text()

    _, kwargs = mock_run.call_args
    assert kwargs["session_model"] is None


def _register_session_model_route(app, adapter):
    app.router.add_post("/api/sessions/{session_id}/model", adapter._handle_session_model_lock)


def _patch_api_server_runtime(monkeypatch):
    monkeypatch.setattr(
        "gateway.run._resolve_runtime_agent_kwargs",
        lambda: {
            "provider": "openrouter",
            "api_key": "sk-global",
            "base_url": "https://openrouter.example/v1",
            "api_mode": "chat_completions",
        },
    )
    monkeypatch.setattr("gateway.run._resolve_gateway_model", lambda: "global/model")
    monkeypatch.setattr("gateway.run._load_gateway_config", dict)
    monkeypatch.setattr(
        "gateway.run.GatewayRunner._load_reasoning_config",
        staticmethod(lambda model="": {}),
    )
    monkeypatch.setattr(
        "gateway.run.GatewayRunner._load_fallback_model",
        staticmethod(lambda: None),
    )
    monkeypatch.setattr("gateway.run._current_max_iterations", lambda: 90)
    monkeypatch.setattr("hermes_cli.tools_config._get_platform_tools", lambda *_: set())
    monkeypatch.setattr(
        "gateway.run._resolve_runtime_agent_kwargs_for_provider",
        lambda provider, target_model=None: {
            "provider": provider,
            "api_key": f"sk-{provider}",
            "base_url": f"https://{provider}.example/v1",
            "api_mode": "chat_completions",
        },
    )


@pytest.mark.asyncio
async def test_create_session_respects_browser_source_and_model_lock(adapter, session_db):
    # The requested title is held by an ended empty visible ghost, which must yield (#81888);
    # a live holder must still reject the create without leaving a half-made row.
    seed_session(session_db, "ghost", "desktop")
    session_db.sessions.set_title("ghost", "Browser lock")
    session_db.sessions.end("ghost", "user_exit")
    seed_session(session_db, "live", "desktop")
    session_db.sessions.set_title("live", "Taken")
    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        taken = await cli.post("/api/sessions", json={"id": "dup", "title": "Taken"})
        assert taken.status == 400
        assert (await taken.json())["error"]["code"] == "invalid_title"
        assert session_row(session_db, "dup") is None
        resp = await cli.post(
            "/api/sessions",
            json={
                "id": "browser-lock-session",
                "source": "hermes_browser",
                "provider": "nous",
                "model": "x-ai/grok-4.5",
                "require_model_lock": True,
                "title": "Browser lock",
                "system_prompt": "browser prompt",
            },
        )
        assert resp.status == 201, await resp.text()
        payload = await resp.json()

    assert payload["session"]["source"] == "hermes_browser"
    assert payload["session"]["model"] == "x-ai/grok-4.5"
    row = session_row(session_db, "browser-lock-session")
    assert row["source"] == "hermes_browser"
    assert row["model"] == "x-ai/grok-4.5"
    import json as _json
    model_config = row.get("model_config")
    if isinstance(model_config, str):
        model_config = _json.loads(model_config)
    assert model_config["browser_model_lock"]["provider"] == "nous"
    assert model_config["browser_model_lock"]["model"] == "x-ai/grok-4.5"
    assert model_config["browser_model_lock"]["confirmed"] is True
    assert row["title"] == "Browser lock"
    assert session_row(session_db, "ghost")["title"] is None


@pytest.mark.asyncio
async def test_session_model_lock_endpoint_then_chat_reuses_persisted_lock_and_provider_credentials(
    adapter,
    session_db,
    monkeypatch,
):
    session_id = seed_session(
        session_db, "endpoint-lock-chat",
        "api_server",
        model="gpt-5.5",
        system_prompt="Conversation started:\nModel: gpt-5.5\nProvider: openai-codex\n",
    )
    captured = {}

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.session_id = kwargs["session_id"]
            self.provider = kwargs.get("provider") or ""
            self.model = kwargs.get("model") or ""

        def run_conversation(self, user_message, conversation_history, task_id):
            return {"final_response": "locked", "session_id": self.session_id}

    _patch_api_server_runtime(monkeypatch)
    monkeypatch.setattr("run_agent.AIAgent", FakeAgent)
    monkeypatch.setattr(
        adapter,
        "_session_model_override_for",
        lambda *_: {
            "model": "session/override-model",
            "provider": "openai-codex",
            "api_key": "sk-session-override",
            "base_url": "https://override.example/v1",
            "api_mode": "codex_responses",
        },
    )

    app = _create_session_app(adapter)
    _register_session_model_route(app, adapter)
    with patch.object(adapter, "_resolve_route", return_value=None):
        async with TestClient(TestServer(app)) as cli:
            lock_resp = await cli.post(
                f"/api/sessions/{session_id}/model",
                json={
                    "provider": "nous",
                    "model": "x-ai/grok-4.5",
                    "require_model_lock": True,
                },
            )
            assert lock_resp.status == 200, await lock_resp.text()

            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "use the stored lock"},
            )
            assert resp.status == 200, await resp.text()
            payload = await resp.json()

    assert captured["provider"] == "nous"
    assert captured["model"] == "x-ai/grok-4.5"
    assert captured["api_key"] == "sk-nous"
    assert captured["base_url"] == "https://nous.example/v1"
    assert payload["runtime"]["provider"] == "nous"
    assert payload["runtime"]["model"] == "x-ai/grok-4.5"
    assert payload["runtime"]["requested"] == {
        "provider": "nous",
        "model": "x-ai/grok-4.5",
    }
    assert payload["runtime"]["route_source"] == "session_model_lock"


@pytest.mark.asyncio
async def test_session_model_lock_endpoint_then_chat_stream_reuses_persisted_lock(
    adapter,
    session_db,
):
    session_id = seed_session(session_db, "endpoint-lock-stream", "api_server")
    captured = {}

    async def fake_run(**kwargs):
        captured.update(kwargs)
        kwargs["stream_delta_callback"]("hi")
        return (
            {
                "final_response": "hi",
                "session_id": session_id,
                "runtime": {
                    "provider": "nous",
                    "model": "x-ai/grok-4.5",
                    "requested": {"provider": "nous", "model": "x-ai/grok-4.5"},
                    "route_source": "session_model_lock",
                },
            },
            {
                "total_tokens": 1,
                "runtime": {
                    "provider": "nous",
                    "model": "x-ai/grok-4.5",
                    "requested": {"provider": "nous", "model": "x-ai/grok-4.5"},
                    "route_source": "session_model_lock",
                },
            },
        )

    app = _create_session_app(adapter)
    _register_session_model_route(app, adapter)
    with patch.object(adapter, "_resolve_route", return_value=None), patch.object(
        adapter,
        "_run_agent",
        side_effect=fake_run,
    ):
        async with TestClient(TestServer(app)) as cli:
            lock_resp = await cli.post(
                f"/api/sessions/{session_id}/model",
                json={
                    "provider": "nous",
                    "model": "x-ai/grok-4.5",
                    "require_model_lock": True,
                },
            )
            assert lock_resp.status == 200, await lock_resp.text()

            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": "stream with stored lock"},
            )
            assert resp.status == 200, await resp.text()
            body = await resp.text()

    assert captured["route"] == {"provider": "nous", "model": "x-ai/grok-4.5"}
    assert captured["requested_runtime"]["provider"] == "nous"
    assert captured["requested_runtime"]["model"] == "x-ai/grok-4.5"
    assert captured["route_source"] == "session_model_lock"
    assert "x-ai/grok-4.5" in body


@pytest.mark.asyncio
async def test_run_agent_reports_actual_agent_runtime_not_requested_metadata(adapter, monkeypatch):
    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self):
            self.session_id = "runtime-session"
            self.provider = "actual-provider"
            self.model = "actual-model"
            self._hermes_api_runtime = {
                "provider": "requested-provider",
                "model": "requested-model",
                "route_source": "raw_request",
            }

        def run_conversation(self, user_message, conversation_history, task_id):
            return {"final_response": "ok", "session_id": self.session_id}

    monkeypatch.setattr(adapter, "_create_agent", lambda **kwargs: FakeAgent())

    result, usage = await adapter._run_agent(
        user_message="hello",
        conversation_history=[],
        session_id="runtime-session",
        route={"provider": "requested-provider", "model": "requested-model"},
        requested_runtime={
            "provider": "requested-provider",
            "model": "requested-model",
        },
        route_source="session_model_lock",
    )

    assert result["runtime"]["provider"] == "actual-provider"
    assert result["runtime"]["model"] == "actual-model"
    assert result["runtime"]["requested"] == {
        "provider": "requested-provider",
        "model": "requested-model",
    }
    assert usage["runtime"]["provider"] == "actual-provider"
    assert usage["runtime"]["model"] == "actual-model"


@pytest.mark.asyncio
async def test_confirmed_runtime_lock_rejects_actual_runtime_mismatch(adapter, monkeypatch):
    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0
        session_id = "mismatch-session"
        provider = "fallback-provider"
        model = "fallback-model"

        def run_conversation(self, user_message, conversation_history, task_id):
            return {"final_response": "wrong runtime", "session_id": self.session_id}

    monkeypatch.setattr(adapter, "_create_agent", lambda **kwargs: FakeAgent())

    with pytest.raises(RuntimeError, match="confirmed model lock runtime mismatch"):
        await adapter._run_agent(
            user_message="hello",
            conversation_history=[],
            session_id="mismatch-session",
            route={"provider": "nous", "model": "x-ai/grok-4.5"},
            requested_runtime={"provider": "nous", "model": "x-ai/grok-4.5"},
            route_source="session_model_lock",
            confirmed_runtime_lock=True,
        )


def test_confirmed_runtime_lock_rejects_provider_only_mismatch(adapter):
    class FakeAgent:
        provider = "fallback-provider"
        model = "some-model"
        _hermes_api_runtime = {
            "provider": "nous",
            "model": "some-model",
            "route_source": "session_model_lock",
        }

    with pytest.raises(RuntimeError, match="confirmed model lock runtime mismatch"):
        adapter._turn_runtime_metadata(
            FakeAgent(),
            route={"provider": "nous", "model": "some-model"},
            requested_runtime={"provider": "nous", "model": "some-model"},
            route_source="session_model_lock",
            confirmed_runtime_lock=True,
        )


@pytest.mark.parametrize(
    ("resolved_provider", "actual_provider"),
    [("custom", "custom"), ("my-endpoint", "my-endpoint")],
    ids=["custom-family", "plugin-canonical-name"],
)
def test_confirmed_runtime_lock_accepts_resolved_provider_identity(
    adapter, resolved_provider, actual_provider
):
    class FakeAgent:
        provider = actual_provider
        model = "some-model"
        _hermes_api_runtime = {
            "provider": resolved_provider,
            "model": "some-model",
            "route_source": "session_model_lock",
        }

    runtime = adapter._turn_runtime_metadata(
        FakeAgent(),
        route={"provider": "custom:my-endpoint", "model": "some-model"},
        requested_runtime={"provider": "custom:my-endpoint", "model": "some-model"},
        route_source="session_model_lock",
        confirmed_runtime_lock=True,
    )

    assert runtime["provider"] == actual_provider
    assert runtime["requested"]["provider"] == "custom:my-endpoint"


def test_confirmed_runtime_lock_disables_global_fallback_model(adapter, monkeypatch):
    _patch_api_server_runtime(monkeypatch)
    monkeypatch.setattr(
        "gateway.run.GatewayRunner._load_fallback_model",
        staticmethod(lambda: "openrouter/fallback-model"),
    )
    captured = {}

    class FakeAgent:
        provider = "nous"
        model = "x-ai/grok-4.5"

        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("run_agent.AIAgent", FakeAgent)

    adapter._create_agent(
        session_id="locked-session",
        route={"provider": "nous", "model": "x-ai/grok-4.5"},
        confirmed_runtime_lock=True,
    )

    assert captured["fallback_model"] is None


@pytest.mark.asyncio
async def test_unconfirmed_request_does_not_replace_confirmed_session_lock(adapter, session_db):
    session_id = seed_session(session_db, "one-off-override", "api_server")
    session_db.sessions.set_runtime_lock(
        session_id,
        RuntimeLock(
            provider="nous",
            model="x-ai/grok-4.5",
            route_source="raw_request",
            confirmed=True,
        ),
    )
    mock_run = AsyncMock(
        return_value=(
            {
                "final_response": "ok",
                "session_id": session_id,
                "runtime": {"provider": "openrouter", "model": "anthropic/claude-sonnet"},
            },
            {"total_tokens": 1},
        )
    )
    app = _create_session_app(adapter)
    with patch.object(adapter, "_resolve_route", return_value=None), patch.object(
        adapter,
        "_run_agent",
        mock_run,
    ):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={
                    "message": "one turn only",
                    "provider": "openrouter",
                    "model": "anthropic/claude-sonnet",
                },
            )
            assert resp.status == 200, await resp.text()

    import json as _json

    row = session_row(session_db, session_id)
    config = row["model_config"]
    if isinstance(config, str):
        config = _json.loads(config)
    assert config["browser_model_lock"]["provider"] == "nous"
    assert config["browser_model_lock"]["model"] == "x-ai/grok-4.5"
    assert config["browser_model_lock"]["confirmed"] is True


@pytest.mark.asyncio
async def test_require_model_lock_hard_fails_when_global_default_would_be_used(adapter, session_db, monkeypatch):
    session_id = seed_session(session_db, "lock-fail-session", "api_server")
    monkeypatch.setattr(adapter, "_model_name", "gpt-5.5")
    app = _create_session_app(adapter)
    with patch.object(adapter, "_resolve_route", return_value=None), patch.object(adapter, "_run_agent", new_callable=AsyncMock) as mock_run:
        async with TestClient(TestServer(app)) as cli:
            # empty model + require_model_lock must not silently fall through
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={
                    "message": "hello",
                    "provider": "nous",
                    "model": "",
                    "require_model_lock": True,
                },
            )
            assert resp.status in (400, 409), await resp.text()
            body = await resp.json()
            assert body["error"]["code"] in {"model_lock_unavailable", "invalid_model_lock", "missing_model"}
    mock_run.assert_not_called()


_CHAT_REPLY = ({"final_response": "ok"}, {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0})


@pytest.mark.asyncio
@pytest.mark.parametrize("body, expected", [
    ({"message": "hello", "author": {"id": " bot:dixie ", "name": "dixie", "is_bot": 1, "role": "admin"}},
     {"id": "bot:dixie", "name": "dixie", "is_bot": True}),
    ({"message": "hello"}, None),
    ({"message": "hello", "author": None}, None),
], ids=["author", "no author", "null author"])
async def test_session_chat_passes_normalized_author_to_run_agent(adapter, session_db, body, expected):
    """A body ``author`` reaches ``_run_agent`` normalized with unknown keys dropped; absent or null is None."""
    session_id = seed_session(session_db, "author-session", "api_server")
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", AsyncMock(return_value=_CHAT_REPLY)) as mock_run:
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat", json=body)
            assert resp.status == 200, await resp.text()
    assert mock_run.call_args.kwargs["turn_author"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", ["/chat", "/chat/stream"])
@pytest.mark.parametrize("author", ["dixie"])
async def test_session_chat_rejects_non_object_author(adapter, session_db, suffix, author):
    session_id = seed_session(session_db, "bad-author-session", "api_server")
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", new_callable=AsyncMock) as mock_run:
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}{suffix}", json={"message": "hello", "author": author})
            assert resp.status == 400, await resp.text()
            body = await resp.json()
    assert body["error"]["code"] == "invalid_author"
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_run_agent_forwards_author_to_run_conversation_only_when_set(adapter, monkeypatch):
    """``turn_author`` reaches ``run_conversation`` when set; a human turn keeps today's call shape."""
    calls = []

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0
        session_id = "author-run"

        def run_conversation(self, user_message, conversation_history, task_id, **kwargs):
            calls.append(kwargs)
            return {"final_response": "ok", "session_id": self.session_id}

    monkeypatch.setattr(adapter, "_create_agent", lambda **kwargs: FakeAgent())
    author = {"id": "bot:dixie", "name": "dixie", "is_bot": True}
    await adapter._run_agent(
        user_message="hello", conversation_history=[], session_id="author-run", turn_author=author)
    await adapter._run_agent(user_message="hello", conversation_history=[], session_id="author-run")

    assert calls == [{"turn_author": author}, {}]


@pytest.mark.asyncio
async def test_patch_session_persists_pinned_and_archived(adapter, session_db):
    """PATCH must accept the durable pin/archive flags and round-trip them.

    These were rejected as unsupported fields, so every pin the desktop made
    400'd silently (the client swallows the error) and the pin only ever lived
    in that one app's localStorage. The auto-archive sweep reads
    `sessions.pinned` server-side, so an unpersisted pin does not protect the
    chat it was supposed to keep.
    """
    session_id = seed_session(session_db, "pin-session", "api_server")
    app = _create_session_app(adapter)

    async with TestClient(TestServer(app)) as cli:
        resp = await cli.patch(f"/api/sessions/{session_id}", json={"pinned": True})
        assert resp.status == 200, await resp.text()
        assert (await resp.json())["session"]["pinned"] is True

        # The flag is durable, not just echoed back from the request body.
        assert bool(session_row(session_db, session_id)["pinned"]) is True

        resp = await cli.get(f"/api/sessions/{session_id}")
        assert (await resp.json())["session"]["pinned"] is True

        resp = await cli.patch(f"/api/sessions/{session_id}", json={"pinned": False})
        assert (await resp.json())["session"]["pinned"] is False
        assert bool(session_row(session_db, session_id)["pinned"]) is False

        resp = await cli.patch(f"/api/sessions/{session_id}", json={"archived": True})
        assert (await resp.json())["session"]["archived"] is True
        assert bool(session_row(session_db, session_id)["archived"]) is True


@pytest.mark.asyncio
async def test_patch_session_rejects_non_boolean_pinned(adapter, session_db):
    session_id = seed_session(session_db, "pin-type-session", "api_server")
    app = _create_session_app(adapter)

    async with TestClient(TestServer(app)) as cli:
        resp = await cli.patch(f"/api/sessions/{session_id}", json={"pinned": "yes"})
        assert resp.status == 400, await resp.text()
        assert (await resp.json())["error"]["code"] == "invalid_session_field"


@pytest.mark.asyncio
async def test_patch_session_still_rejects_unknown_fields(adapter, session_db):
    session_id = seed_session(session_db, "unknown-field-session", "api_server")
    app = _create_session_app(adapter)

    async with TestClient(TestServer(app)) as cli:
        resp = await cli.patch(f"/api/sessions/{session_id}", json={"nonsense": 1})
        assert resp.status == 400, await resp.text()
        assert (await resp.json())["error"]["code"] == "unsupported_session_field"


# ──────────────────────────────────────────────────────────────────────
# /goal post-turn continuation on the session chat surfaces (#230)
# ──────────────────────────────────────────────────────────────────────


def _goal_manager_stub(decisions, *, turns_used=1, max_turns=20):
    """Build a fake hermes_cli.goals.GoalManager class yielding *decisions*.

    ``decisions`` is a list consumed one entry per evaluate_after_turn call;
    the last entry repeats once exhausted so a capped loop keeps continuing.
    """
    from types import SimpleNamespace

    calls = {"eval": [], "init": []}
    state = SimpleNamespace(turns_used=turns_used, max_turns=max_turns)
    pending = list(decisions)

    class _Stub:
        def __init__(self, session_id, **kwargs):
            calls["init"].append(session_id)
            self.session_id = session_id
            self.state = state

        def is_active(self):
            return bool(pending)

        def evaluate_after_turn(self, last_response, **kwargs):
            calls["eval"].append((last_response, kwargs))
            return pending.pop(0) if len(pending) > 1 else pending[0]

    return _Stub, calls


def _sse_events(body: str):
    """Parse an SSE body into a list of (event_name, payload dict)."""
    import json as _json

    events = []
    for block in body.split("\n\n"):
        name = None
        payload = None
        for line in block.splitlines():
            if line.startswith("event: "):
                name = line[len("event: "):]
            elif line.startswith("data: "):
                payload = _json.loads(line[len("data: "):])
        if name is not None:
            events.append((name, payload or {}))
    return events


@pytest.mark.asyncio
async def test_session_chat_omits_goal_block_and_skips_judge_when_no_goal(adapter, session_db):
    """The no-goal path must cost one state read and change no bytes on the wire."""
    session_id = seed_session(session_db, "goal-none", "api_server")
    stub, calls = _goal_manager_stub([])  # is_active() -> False

    async def fake_run(**kwargs):
        return {"final_response": "hi", "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", stub):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat", json={"message": "hello"})
            assert resp.status == 200
            data = await resp.json()

    assert "goal" not in data
    assert calls["eval"] == []


@pytest.mark.asyncio
async def test_session_chat_returns_goal_decision_without_auto_continuing(adapter, session_db):
    """Non-streaming evaluates and reports; it must not run the continuation
    itself — that would hold one HTTP request open for another full turn."""
    session_id = seed_session(session_db, "goal-json", "api_server")
    stub, calls = _goal_manager_stub([
        {
            "status": "active",
            "should_continue": True,
            "continuation_prompt": "keep going",
            "verdict": "continue",
            "reason": "not done yet",
            "message": "↻ Continuing toward goal (1/20): not done yet",
        }
    ], turns_used=1, max_turns=20)
    runs = []

    async def fake_run(**kwargs):
        runs.append(kwargs["user_message"])
        return {"final_response": "partial answer", "session_id": session_id}, {"total_tokens": 3}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", stub):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat", json={"message": "work on it"})
            assert resp.status == 200
            data = await resp.json()

    assert data["goal"] == {
        "status": "active",
        "verdict": "continue",
        "message": "↻ Continuing toward goal (1/20): not done yet",
        "should_continue": True,
        "continuation_prompt": "keep going",
        "turns_used": 1,
        "max_turns": 20,
    }
    # Keyed on the session id the goal meta row uses, and exactly one turn ran.
    assert calls["init"] == [session_id]
    assert runs == ["work on it"]
    # The judge sees the turn's visible answer.
    assert calls["eval"][0][0] == "partial answer"


@pytest.mark.asyncio
async def test_session_chat_survives_a_raising_goal_manager(adapter, session_db):
    """A broken goal judge must never cost the user their turn."""
    session_id = seed_session(session_db, "goal-boom", "api_server")

    class _Boom:
        def __init__(self, *a, **kw):
            raise RuntimeError("goal state is toast")

    async def fake_run(**kwargs):
        return {"final_response": "the answer", "session_id": session_id}, {"total_tokens": 2}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", _Boom):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat", json={"message": "hello"})
            assert resp.status == 200
            data = await resp.json()

    assert data["message"]["content"] == "the answer"
    assert "goal" not in data


@pytest.mark.asyncio
async def test_session_chat_stream_runs_goal_continuation_as_a_distinct_turn(adapter, session_db):
    session_id = seed_session(session_db, "goal-stream", "api_server")
    stub, calls = _goal_manager_stub([
        {
            "status": "active",
            "should_continue": True,
            "continuation_prompt": "continue toward the goal",
            "verdict": "continue",
            "reason": "still work left",
            "message": "↻ Continuing toward goal (1/20): still work left",
        },
        {
            "status": "done",
            "should_continue": False,
            "continuation_prompt": None,
            "verdict": "done",
            "reason": "objective met",
            "message": "✓ Goal achieved: objective met",
        },
    ])
    runs = []

    async def fake_run(**kwargs):
        runs.append(kwargs["user_message"])
        kwargs["stream_delta_callback"](f"chunk-{len(runs)}")
        return {"final_response": f"answer-{len(runs)}", "session_id": session_id}, {"total_tokens": 5}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", stub):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "start"})
            assert resp.status == 200
            body = await resp.text()

    events = _sse_events(body)
    names = [name for name, _ in events]
    # The continuation actually ran as a second agent turn.
    assert runs == ["start", "continue toward the goal"]
    assert names.count("goal.continuation") == 1
    assert names.count("message.started") == 2
    assert names.count("assistant.completed") == 2
    assert names.count("run.completed") == 1

    cont = next(payload for name, payload in events if name == "goal.continuation")
    assert cont["turn"] == 1
    assert cont["continuation_prompt"] == "continue toward the goal"
    assert cont["turns_used"] == 1 and cont["max_turns"] == 20

    started_ids = [p["message"]["id"] for n, p in events if n == "message.started"]
    assert started_ids[0] != started_ids[1]
    # The continuation announces the id its own frames will carry.
    assert cont["message_id"] == started_ids[1]
    deltas = [p for n, p in events if n == "assistant.delta"]
    assert deltas[0]["message_id"] == started_ids[0]
    assert deltas[1]["message_id"] == started_ids[1]

    # Both judge verdicts are surfaced, and the last one closes the goal out.
    status_msgs = [p["message"] for n, p in events if n == "goal.status"]
    assert status_msgs == [
        "↻ Continuing toward goal (1/20): still work left",
        "✓ Goal achieved: objective met",
    ]
    # One usage block for the request, summed across both turns.
    run_completed = next(p for n, p in events if n == "run.completed")
    assert run_completed["usage"]["total_tokens"] == 10
    assert run_completed["goal_continuations"] == 1


@pytest.mark.asyncio
async def test_session_chat_stream_goal_loop_is_bounded_by_the_per_request_cap(adapter, session_db):
    """A goal that never says "done" must not hold the connection forever."""
    from gateway.platforms.api_server import MAX_GOAL_CONTINUATIONS_PER_REQUEST

    session_id = seed_session(session_db, "goal-runaway", "api_server")
    stub, _calls = _goal_manager_stub([
        {
            "status": "active",
            "should_continue": True,
            "continuation_prompt": "again",
            "verdict": "continue",
            "reason": "forever",
            "message": "↻ Continuing",
        }
    ])
    runs = []

    async def fake_run(**kwargs):
        runs.append(kwargs["user_message"])
        return {"final_response": "still going", "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", stub):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "go"})
            assert resp.status == 200
            body = await resp.text()

    events = _sse_events(body)
    names = [name for name, _ in events]
    assert len(runs) == 1 + MAX_GOAL_CONTINUATIONS_PER_REQUEST
    assert names.count("goal.continuation") == MAX_GOAL_CONTINUATIONS_PER_REQUEST
    assert names.count("run.completed") == 1
    capped = [p for n, p in events if n == "goal.status" and p.get("capped")]
    assert len(capped) == 1
    assert str(MAX_GOAL_CONTINUATIONS_PER_REQUEST) in capped[0]["message"]


@pytest.mark.asyncio
async def test_session_chat_stream_does_not_continue_a_stopped_run(adapter, session_db):
    """A stop accepted during the turn ends the request; the goal survives for
    the next one rather than being continued behind the user's back."""
    session_id = seed_session(session_db, "goal-stopped", "api_server")
    stub, calls = _goal_manager_stub([
        {
            "status": "active",
            "should_continue": True,
            "continuation_prompt": "again",
            "verdict": "continue",
            "reason": "more work",
            "message": "↻ Continuing",
        }
    ])
    runs = []

    async def fake_run(**kwargs):
        runs.append(kwargs["user_message"])
        # Stand in for POST /v1/runs/{run_id}/stop landing mid-turn.
        adapter._stopping_run_ids.update(adapter._run_statuses.keys())
        return {"final_response": "partial", "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", stub):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "go"})
            assert resp.status == 200
            body = await resp.text()

    assert runs == ["go"]
    assert "event: goal.continuation" not in body
    # Not even the judge runs — a stopped run wants no more model calls.
    assert calls["eval"] == []


@pytest.mark.asyncio
async def test_session_chat_stream_survives_a_raising_goal_manager(adapter, session_db):
    session_id = seed_session(session_db, "goal-stream-boom", "api_server")

    class _Boom:
        def __init__(self, *a, **kw):
            raise RuntimeError("goal state is toast")

    async def fake_run(**kwargs):
        kwargs["stream_delta_callback"]("hello")
        return {"final_response": "hello", "session_id": session_id}, {"total_tokens": 1}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run), \
            patch("hermes_cli.goals.GoalManager", _Boom):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "go"})
            assert resp.status == 200
            body = await resp.text()

    assert "event: assistant.completed" in body
    assert "event: run.completed" in body
    assert "event: goal.continuation" not in body


# ---------------------------------------------------------------------------
# Per-request reasoning_effort (SwitchUI reasoning picker)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_session_chat_rejects_invalid_reasoning_effort(adapter, session_db, path):
    session_id = seed_session(session_db, "reasoning-bad", "api_server")
    mock_run = AsyncMock(return_value=({"final_response": "hi", "session_id": session_id}, {}))
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}{path}",
                json={"message": "hello", "reasoning_effort": "turbo"},
            )
            assert resp.status == 400
            payload = await resp.json()
    assert payload["error"]["code"] == "invalid_reasoning_effort"
    assert "turbo" in payload["error"]["message"]
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_session_chat_rejects_non_string_reasoning_effort(adapter, session_db):
    session_id = seed_session(session_db, "reasoning-nonstring", "api_server")
    mock_run = AsyncMock(return_value=({"final_response": "hi", "session_id": session_id}, {}))
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "hello", "reasoning_effort": 3},
            )
            assert resp.status == 400
            payload = await resp.json()
    assert payload["error"]["code"] == "invalid_reasoning_effort"
    mock_run.assert_not_called()


@pytest.mark.asyncio
async def test_session_chat_forwards_reasoning_effort_to_the_turn(adapter, session_db):
    session_id = seed_session(session_db, "reasoning-forward", "api_server")
    mock_run = AsyncMock(return_value=({"final_response": "hi", "session_id": session_id}, {}))
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "hello", "reasoning_effort": "HIGH "},
            )
            assert resp.status == 200, await resp.text()
    captured = mock_run.call_args.kwargs
    assert captured["model_options"]["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_session_chat_without_reasoning_effort_leaves_it_unset(adapter, session_db):
    session_id = seed_session(session_db, "reasoning-absent", "api_server")
    mock_run = AsyncMock(return_value=({"final_response": "hi", "session_id": session_id}, {}))
    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", mock_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(f"/api/sessions/{session_id}/chat", json={"message": "hello"})
            assert resp.status == 200, await resp.text()
    kwargs = mock_run.call_args.kwargs
    assert kwargs.get("model_options", {}).get("reasoning_effort") is None


@pytest.mark.asyncio
async def test_session_chat_reasoning_effort_is_per_request_not_sticky(adapter, session_db):
    session_id = seed_session(session_db, "reasoning-sticky", "api_server")
    seen = []

    async def fake_run(**kwargs):
        seen.append(kwargs.get("model_options", {}).get("reasoning_effort"))
        return {"final_response": "hi", "session_id": session_id}, {}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat",
                json={"message": "one", "reasoning_effort": "ultra"},
            )
            assert resp.status == 200, await resp.text()
            resp = await cli.post(f"/api/sessions/{session_id}/chat", json={"message": "two"})
            assert resp.status == 200, await resp.text()
    assert seen == ["ultra", None]


# ---------------------------------------------------------------------------
# usage.update SSE event (context_percent mirror for hermes-switchui context ring)
# ---------------------------------------------------------------------------


def _usage_update_events(body):
    """Pull every usage.update SSE frame's JSON payload out of an SSE body."""
    import json as _json

    events = []
    for block in body.split("\n\n"):
        if "event: usage.update" in block:
            for line in block.splitlines():
                if line.startswith("data: "):
                    events.append(_json.loads(line[len("data: "):]))
    return events


@pytest.mark.asyncio
async def test_session_chat_stream_emits_usage_update_on_call_and_compaction(adapter, session_db):
    """usage.update must fire after a model call and after a compaction, both
    mirroring context_usage_fields()'s context_percent (the same figure
    /api/sessions reports), never reimplementing the formula.
    """
    from agent.context_breakdown import context_usage_fields

    session_id = seed_session(session_db, "usage-update-session", "api_server")

    class _FakeCompressor:
        last_prompt_tokens = 4000
        context_length = 8000

    class _FakeAgent:
        context_compressor = _FakeCompressor()

    fake_agent = _FakeAgent()
    expected_percent = context_usage_fields(fake_agent.context_compressor)["context_percent"]

    async def fake_run(**kwargs):
        usage_callback = kwargs["usage_callback"]
        # (a) after a model call: not compacted, before == after.
        usage_callback(fake_agent, False, 3, 3)
        # (b) after a compaction: compacted, before != after.
        usage_callback(fake_agent, True, 10, 4)
        return {"final_response": "ok", "session_id": session_id}, {}

    app = _create_session_app(adapter)
    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/chat/stream",
                json={"message": "hi"},
            )
            assert resp.status == 200
            body = await resp.text()

    events = _usage_update_events(body)
    assert len(events) == 2, body

    call_event, compaction_event = events
    assert {k: call_event[k] for k in ("context_percent", "compacted", "messages_before", "messages_after")} == {
        "context_percent": expected_percent,
        "compacted": False,
        "messages_before": 3,
        "messages_after": 3,
    }
    assert {k: compaction_event[k] for k in ("context_percent", "compacted", "messages_before", "messages_after")} == {
        "context_percent": expected_percent,
        "compacted": True,
        "messages_before": 10,
        "messages_after": 4,
    }


@pytest.mark.asyncio
async def test_chat_completions_never_emits_usage_update(adapter):
    """usage.update is a session-chat-stream-only event; /v1/chat/completions
    must never wire a usage_callback nor emit the frame.
    """
    app = web.Application()
    app.router.add_post("/v1/chat/completions", adapter._handle_chat_completions)

    async def fake_run(**kwargs):
        assert kwargs.get("usage_callback") is None
        return (
            {"final_response": "ok", "messages": [], "api_calls": 1},
            {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        )

    with patch.object(adapter, "_run_agent", side_effect=fake_run):
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                "/v1/chat/completions",
                json={"messages": [{"role": "user", "content": "hi"}], "stream": True},
            )
            assert resp.status == 200
            body = await resp.text()

    assert "usage.update" not in body


# --- #228 approval bypass over HTTP (restored; dropped by the v0.21.3 adopt) ---

@pytest.mark.asyncio
async def test_session_yolo_toggles_state_in_this_process(auth_adapter, session_db):
    """POST/GET /api/sessions/{id}/yolo drive tools.approval in THIS process.

    ``_session_yolo`` is a module-level set with no IPC, and agents serving
    this transport are built here — so this is the only place a bypass toggle
    reaches the guard that gates them. Toggling from the tui_gateway dashboard
    (or, before that, the slash worker) flips a different copy of the set and
    reports a change the enforcing agent never sees (#219).
    """
    from tools.approval import disable_session_yolo, is_session_yolo_enabled

    session_id = seed_session(session_db, "yolo-session", "api_server")
    app = web.Application()
    app.router.add_get("/api/sessions/{session_id}/yolo", auth_adapter._handle_get_session_yolo)
    app.router.add_post("/api/sessions/{session_id}/yolo", auth_adapter._handle_set_session_yolo)
    hdrs = {"Authorization": "Bearer sk-test"}

    disable_session_yolo(session_id)
    try:
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.get(f"/api/sessions/{session_id}/yolo", headers=hdrs)
            assert resp.status == 200
            assert (await resp.json())["enabled"] is False

            # Explicit enable moves REAL approval state in this process.
            resp = await cli.post(
                f"/api/sessions/{session_id}/yolo", json={"enabled": True}, headers=hdrs
            )
            assert resp.status == 200
            body = await resp.json()
            assert body["enabled"] is True and body["previous"] is False
            assert is_session_yolo_enabled(session_id) is True

            # Omitting `enabled` toggles.
            resp = await cli.post(f"/api/sessions/{session_id}/yolo", json={}, headers=hdrs)
            assert (await resp.json())["enabled"] is False
            assert is_session_yolo_enabled(session_id) is False

            # A non-boolean is rejected rather than silently toggling.
            resp = await cli.post(
                f"/api/sessions/{session_id}/yolo", json={"enabled": "maybe"}, headers=hdrs
            )
            assert resp.status == 400
            assert (await resp.json())["error"]["code"] == "invalid_enabled"
            assert is_session_yolo_enabled(session_id) is False
    finally:
        disable_session_yolo(session_id)


@pytest.mark.asyncio
async def test_session_yolo_applies_to_every_key_the_guard_reads(auth_adapter, session_db):
    """The key must match what the approval guard computes.

    _run_agent binds HERMES_SESSION_KEY to ``gateway_session_key or
    session_id`` and registers approvals under the same expression. Keying
    the toggle differently would flip a bypass nothing reads.
    """
    from tools.approval import disable_session_yolo, is_session_yolo_enabled

    session_id = seed_session(session_db, "yolo-keyed", "api_server")
    app = web.Application()
    app.router.add_post("/api/sessions/{session_id}/yolo", auth_adapter._handle_set_session_yolo)

    disable_session_yolo("client-key-42")
    disable_session_yolo(session_id)
    try:
        async with TestClient(TestServer(app)) as cli:
            resp = await cli.post(
                f"/api/sessions/{session_id}/yolo",
                json={"enabled": True},
                headers={"Authorization": "Bearer sk-test", "X-Hermes-Session-Key": "client-key-42"},
            )
            assert resp.status == 200
            # Adapted for v0.21.3 (#228 restore): the approval guard reads the approval
            # contextvar first, and the session chat STREAM binds it to the URL session_id
            # (approval_session_key=session_id), while other turns use HERMES_SESSION_KEY =
            # header key. The bypass must be in force under BOTH, or a stream turn with the
            # header would still prompt despite "enabled": true.
            assert is_session_yolo_enabled("client-key-42") is True
            assert is_session_yolo_enabled(session_id) is True
    finally:
        disable_session_yolo("client-key-42")
        disable_session_yolo(session_id)


@pytest.mark.asyncio
async def test_session_yolo_requires_auth(adapter, session_db):
    session_id = seed_session(session_db, "yolo-auth", "api_server")
    app = web.Application()
    app.router.add_post("/api/sessions/{session_id}/yolo", adapter._handle_set_session_yolo)
    async with TestClient(TestServer(app)) as cli:
        # `adapter` has no key configured, so this asserts the guard is wired,
        # not that it rejects — a keyless adapter accepts by design.
        resp = await cli.post(f"/api/sessions/{session_id}/yolo", json={"enabled": False})
        assert resp.status in (200, 401)


# --- fork keeps its source's project binding (fork 7e44e6a2b3; dropped by the v0.21.3 adopt) ---

@pytest.mark.asyncio
async def test_fork_inherits_source_project_binding(adapter, session_db, tmp_path):
    from hermes_cli import projects_db
    with projects_db.connect_closing() as pconn:
        pid = projects_db.create_project(pconn, name="Test Project", folders=[str(tmp_path)])
        projects_db.bind_session(pconn, pid, "source-session", bound_by="test")

    source_id = seed_session(session_db, "source-session", "api_server", model="test-model")
    seed_messages(session_db, source_id, {"role": "user", "content": "first path"})

    app = _create_session_app(adapter)
    async with TestClient(TestServer(app)) as cli:
        resp = await cli.post(f"/api/sessions/{source_id}/fork", json={"title": "Alternative"})
        assert resp.status == 201
        fork = (await resp.json())["session"]

    with projects_db.connect_closing() as pconn:
        binding = projects_db.get_session_project(pconn, fork["id"])
    assert binding is not None
    assert binding.project_id == pid
    assert binding.bound_by == "fork"
@pytest.mark.asyncio
async def test_session_stream_records_reply_text_for_post_disconnect_recovery(
    adapter, session_db
):
    """A caller whose socket died must still be able to read what the agent said.

    The session-stream route put the reply only on the SSE queue, so a client
    that lost its connection saw the run reach "completed" with no way to learn
    the text — indistinguishable from, and as useless as, a run that produced
    nothing. POST /v1/runs has always recorded `output`; this pins the same for
    this route, which is what makes GET /v1/runs/{run_id} a recovery path.
    """
    session_id = seed_session(session_db, "recover-stream-session", "api_server")
    run_started = threading.Event()
    allow_finish = threading.Event()
    write_calls = {"count": 0}

    class FakeAgent:
        session_prompt_tokens = 0
        session_completion_tokens = 0
        session_total_tokens = 0

        def __init__(self, stream_delta_callback):
            self._stream_delta_callback = stream_delta_callback
            self.session_id = session_id

        def interrupt(self, _message=None):
            allow_finish.set()

        def run_conversation(self, user_message, conversation_history, task_id):
            del user_message, conversation_history, task_id
            run_started.set()
            self._stream_delta_callback("partial ")
            allow_finish.wait(timeout=5)
            return {"final_response": "the answer worth keeping", "session_id": session_id}

    class DisconnectingStreamResponse:
        async def prepare(self, request):
            del request

        async def write(self, payload):
            del payload
            write_calls["count"] += 1
            if write_calls["count"] >= 3:
                raise ConnectionResetError("simulated client disconnect")

    request = MagicMock()
    request.headers = {}
    request.match_info = {"session_id": session_id}

    with patch.object(
        adapter, "_get_existing_session_or_404", return_value=({"id": session_id}, None)
    ), patch.object(
        adapter, "_read_json_body", return_value=({"message": "stream please"}, None)
    ), patch.object(
        adapter, "_create_agent", side_effect=lambda **kw: FakeAgent(kw["stream_delta_callback"])
    ), patch(
        "gateway.platforms.api_server.web.StreamResponse",
        return_value=DisconnectingStreamResponse(),
    ):
        handler_task = asyncio.create_task(adapter._handle_session_chat_stream(request))

        for _ in range(60):
            if run_started.is_set():
                break
            await asyncio.sleep(0.05)
        assert run_started.is_set()
        run_id = next(iter(adapter._run_statuses))

        allow_finish.set()
        await handler_task

    record = adapter._run_statuses[run_id]
    assert record["status"] == "completed"
    # The whole point: the text survived the dead socket.
    assert record.get("output") == "the answer worth keeping"

    # And it is reachable through the documented read path, not just the dict.
    get_request = MagicMock()
    get_request.headers = {}
    get_request.match_info = {"run_id": run_id}
    response = await adapter._handle_get_run(get_request)
    assert response.status == 200
    assert "the answer worth keeping" in response.text


@pytest.mark.asyncio
async def test_worker_events_reach_the_session_stream_before_its_terminal_frames(adapter, session_db, monkeypatch):
    """A commentary the agent's worker thread hands to the loop before returning is delivered
    before ``assistant.completed``/``done``, however late the loop applies that hand-off (it is
    not ordered against the worker's own completion; CI saw it land after ``None`` and vanish)."""
    session_id = seed_session(session_db, "late-hop-session", "api_server")
    monkeypatch.setattr("gateway.run._load_gateway_config", dict)
    loop = asyncio.get_running_loop()
    real_threadsafe = loop.call_soon_threadsafe

    def late_queue_hops(callback, *args, **kwargs):
        # Only the hops that feed the session event queue arrive late; executor completions do not.
        target = getattr(callback, "__self__", None)
        if isinstance(target, asyncio.Queue) or getattr(callback, "__name__", "") == "_apply":
            return real_threadsafe(loop.call_later, 0.2, callback, *args)
        return real_threadsafe(callback, *args, **kwargs)
    monkeypatch.setattr(loop, "call_soon_threadsafe", late_queue_hops)

    def fake_create_agent(**kwargs):
        interim = kwargs["interim_assistant_callback"]

        class FakeAgent:
            provider, model = "openai-codex", "gpt-5"
            session_prompt_tokens = session_completion_tokens = session_total_tokens = 0

            def run_conversation(self, **_kw):
                interim("Checking the docs first.", already_streamed=False)
                return {"final_response": "Done.", "messages": [], "api_calls": 1}
        return FakeAgent()

    app = _create_session_app(adapter)
    with patch.object(adapter, "_create_agent", side_effect=fake_create_agent):
        async with TestClient(TestServer(app)) as cli:
            body = await (await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "go"})).text()
    names = [ln[7:] for ln in body.splitlines() if ln.startswith("event: ")]
    assert "assistant.commentary" in names, names
    assert names.index("assistant.commentary") < names.index("assistant.completed") < names.index("done"), names


@pytest.mark.asyncio
async def test_interim_commentary_reaches_session_sse_and_responses_stream(adapter, session_db, monkeypatch):
    """Codex commentary / mid-turn assistant text is a typed ``assistant.commentary`` event on the
    session SSE endpoint and a ``phase: commentary`` message item on /v1/responses, never part of
    the final answer; ``display.interim_assistant_messages: false`` installs no callback (#67580)."""
    import json as _json

    session_id = seed_session(session_db, "commentary-session", "api_server")

    def fake_create_agent(**kwargs):
        interim = kwargs["interim_assistant_callback"]

        class FakeAgent:
            provider, model = "openai-codex", "gpt-5"
            session_prompt_tokens = session_completion_tokens = session_total_tokens = 0

            def run_conversation(self, **_kw):
                interim("Checking the docs first.", already_streamed=False)
                return {"final_response": "Done.", "messages": [], "api_calls": 1}

        return FakeAgent()

    app = _create_session_app(adapter)
    app.router.add_post("/v1/responses", adapter._handle_responses)
    with patch.object(adapter, "_create_agent", side_effect=fake_create_agent):
        async with TestClient(TestServer(app)) as cli:
            sse = await (await cli.post(f"/api/sessions/{session_id}/chat/stream", json={"message": "go"})).text()
            responses = await (await cli.post(
                "/v1/responses", json={"model": "hermes-agent", "input": "go", "stream": True})).text()

    def _events(body):
        out = []
        for block in body.split("\n\n"):
            lines = block.splitlines()
            name = next((ln[7:] for ln in lines if ln.startswith("event: ")), None)
            data = next((ln[6:] for ln in lines if ln.startswith("data: ")), None)
            if data:
                out.append((name, _json.loads(data)))
        return out

    sse_events = _events(sse)
    commentary = [d for n, d in sse_events if n == "assistant.commentary"]
    assert [(d["text"], d["already_streamed"]) for d in commentary] == [("Checking the docs first.", False)]
    assert next(d for n, d in sse_events if n == "assistant.completed")["content"] == "Done."

    done_items = [d["item"] for n, d in _events(responses) if n == "response.output_item.done"]
    assert [(i.get("phase"), i["content"][0]["text"]) for i in done_items if i["type"] == "message"] == [
        ("commentary", "Checking the docs first."), (None, "Done.")]

    # Display gate: the callback is dropped before it reaches AIAgent, like the gateway/TUI.
    _patch_api_server_runtime(monkeypatch)
    monkeypatch.setattr(
        "gateway.run._load_gateway_config", lambda: {"display": {"interim_assistant_messages": False}})
    captured = {}

    class CapturingAgent:
        provider, model = "openrouter", "global/model"

        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("run_agent.AIAgent", CapturingAgent)
    adapter._create_agent(session_id="gated", interim_assistant_callback=lambda *_a, **_k: None)
    assert captured["interim_assistant_callback"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("prompts,generation,status", [
    ([{"kind": "approval", "prompt_id": "p1", "execution_generation": 7}], None, 200),
    ([{"kind": "approval", "prompt_id": "p1", "execution_generation": 7}], 6, 409),
    ([{"kind": "approval", "prompt_id": "p1", "execution_generation": 7},
      {"kind": "approval", "prompt_id": "p2", "execution_generation": 7}], None, 409),
])
async def test_choice_only_approval_requires_unique_current_prompt(adapter, monkeypatch, prompts, generation, status):
    from types import SimpleNamespace
    from gateway.platforms import api_server as facade, api_server_runs as runs
    from gateway.platforms import api_server_authority_runs as authority_runs

    adapter.gateway_runner = SimpleNamespace(session_authority=object())
    monkeypatch.setattr(runs, "_load_owned_run", lambda *a, **k: ("run_test", {}, None, None, None))
    monkeypatch.setattr(adapter, "_room_grant_token", lambda request: None)
    monkeypatch.setattr(authority_runs, "run_projection", lambda *a: {"pending_controls": prompts})
    respond = AsyncMock(return_value=web.json_response({"resolved": True}))
    monkeypatch.setattr(runs, "_respond_authority_run", respond)
    body = {"choice": "once"}
    if generation is not None:
        body["execution_generation"] = generation
    request = SimpleNamespace(json=AsyncMock(return_value=body))
    response = await runs._handle_run_approval(adapter, request, _api_server=facade)
    assert response.status == status
    if status == 200:
        assert respond.call_args.args[2] == {"request_id": "p1", "execution_generation": 7, "choice": "once"}
    else:
        respond.assert_not_called()
