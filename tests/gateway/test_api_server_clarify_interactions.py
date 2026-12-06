import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from gateway.config import PlatformConfig
from gateway.platforms.api_server import APIServerAdapter
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_read import transcript_rows
from tests.fixtures.storage_seed import seed_session


@pytest.fixture
def adapter():
    ad = APIServerAdapter(PlatformConfig())
    ad._api_key = "test-key"
    return ad


@pytest.fixture
def session_db(_isolate_hermes_home, api_store):
    db = open_persistence(profile_scope())
    api_store(db)
    try:
        yield db
    finally:
        db.close()


def _app(adapter: APIServerAdapter) -> web.Application:
    app = web.Application()
    app.router.add_post("/api/sessions/{session_id}/chat/clarify", adapter._handle_session_clarify)
    app.router.add_post(
        "/api/sessions/{session_id}/chat/interactions/{interaction_id}/respond",
        adapter._handle_session_interaction_respond,
    )
    app.router.add_get("/v1/capabilities", adapter._handle_capabilities)
    return app


@pytest.mark.asyncio
async def test_capabilities_advertises_interaction_respond(adapter):
    async with TestClient(TestServer(_app(adapter))) as cli:
        resp = await cli.get("/v1/capabilities", headers={"Authorization": "Bearer test-key"})
        assert resp.status == 200
        data = await resp.json()
    assert data["endpoints"]["session_chat_interaction_respond"] == {
        "method": "POST",
        "path": "/api/sessions/{session_id}/chat/interactions/{interaction_id}/respond",
    }


@pytest.mark.asyncio
async def test_session_clarify_endpoint_statuses_events_and_persists_receipt(adapter, session_db):
    from approval.clarify_gateway import clear_session, register

    session_id = seed_session(session_db, "clarify-session", "api_server")
    app = _app(adapter)
    events = []
    # Interactive state is keyed by (profile, id); None is the profile for an
    # unprefixed request on a single-profile gateway.
    adapter._clarify_streams[(None, session_id)] = lambda name, payload: events.append((name, payload))
    clarify_id = "clarify_1"
    register(clarify_id, session_id, "Pick a backend path?", ["Core", "Plugin"])
    adapter._session_interactions[(None, clarify_id)] = {
        "interaction_id": clarify_id,
        "clarify_id": clarify_id,
        "kind": "choice",
        "tool_name": "clarify",
        "session_id": session_id,
        "run_id": "run_1",
        "message_id": "msg_1",
        "question": "Pick a backend path?",
        "choices": ["Core", "Plugin"],
    }

    try:
        async with TestClient(TestServer(app)) as cli:
            missing = await cli.post(
                f"/api/sessions/{session_id}/chat/clarify",
                json={"answer": "Core"},
                headers={"Authorization": "Bearer test-key"},
            )
            assert missing.status == 400
            assert (await missing.json())["error"]["code"] == "clarify_id_required"

            ok = await cli.post(
                f"/api/sessions/{session_id}/chat/clarify",
                json={"clarify_id": clarify_id, "answer": "Core"},
                headers={"Authorization": "Bearer test-key"},
            )
            assert ok.status == 200, await ok.text()
            payload = await ok.json()
            assert payload["object"] == "hermes.session.clarify_response"
            assert payload["clarify_id"] == clarify_id
            assert payload["resolved"] is True
    finally:
        clear_session(session_id)

    event_names = [name for name, _ in events]
    assert event_names == ["clarify.responded", "interaction.responded"]
    responded = events[0][1]
    assert responded["clarify_id"] == clarify_id
    assert responded["interaction_id"] == clarify_id
    assert responded["run_id"] == "run_1"
    assert responded["message_id"] == "msg_1"
    assert responded["question"] == "Pick a backend path?"
    assert responded["choices"] == ["Core", "Plugin"]
    assert responded["answer"] == "Core"
    assert responded["selected_answer"] == "Core"
    assert responded["resolved"] is True

    messages = transcript_rows(session_db, session_id)
    receipt_msg = messages[-1]
    assert receipt_msg["role"] == "tool"
    assert receipt_msg["tool_name"] == "clarify"
    receipt = json.loads(receipt_msg["content"])
    assert receipt == {
        "type": "interaction_receipt",
        "kind": "choice",
        "tool_name": "clarify",
        "interaction_id": clarify_id,
        "clarify_id": clarify_id,
        "session_id": session_id,
        "run_id": "run_1",
        "message_id": "msg_1",
        "question": "Pick a backend path?",
        "choices": ["Core", "Plugin"],
        "selected_answer": "Core",
        "resolved": True,
    }


@pytest.mark.asyncio
async def test_session_interaction_respond_endpoint_resolves_clarify(adapter, session_db):
    from approval.clarify_gateway import clear_session, register

    session_id = seed_session(session_db, "interaction-session", "api_server")
    interaction_id = "interaction_1"
    register(interaction_id, session_id, "Type a value", None)
    adapter._session_interactions[(None, interaction_id)] = {
        "interaction_id": interaction_id,
        "clarify_id": interaction_id,
        "kind": "text",
        "tool_name": "clarify",
        "session_id": session_id,
        "run_id": "run_2",
        "message_id": "msg_2",
        "question": "Type a value",
        "choices": None,
    }

    try:
        async with TestClient(TestServer(_app(adapter))) as cli:
            ok = await cli.post(
                f"/api/sessions/{session_id}/chat/interactions/{interaction_id}/respond",
                json={"answer": "free text"},
                headers={"Authorization": "Bearer test-key"},
            )
            assert ok.status == 200, await ok.text()
            payload = await ok.json()
            assert payload["object"] == "hermes.session.interaction_response"
            assert payload["interaction_id"] == interaction_id
            assert payload["clarify_id"] == interaction_id
            assert payload["resolved"] is True

            stale = await cli.post(
                f"/api/sessions/{session_id}/chat/interactions/{interaction_id}/respond",
                json={"answer": "again"},
                headers={"Authorization": "Bearer test-key"},
            )
            assert stale.status == 409
            assert (await stale.json())["error"]["code"] == "interaction_not_pending"
    finally:
        clear_session(session_id)

    receipt = json.loads(transcript_rows(session_db, session_id)[-1]["content"])
    assert receipt["kind"] == "text"
    assert receipt["question"] == "Type a value"
    assert receipt["choices"] is None
    assert receipt["selected_answer"] == "free text"
    assert receipt["resolved"] is True
