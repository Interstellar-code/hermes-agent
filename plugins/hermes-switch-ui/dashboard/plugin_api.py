"""FastAPI router for hermes-switch-ui.
Mounted at /api/plugins/hermes-switch-ui/ by web_server._mount_plugin_api_routes().
Mounting is driven by dashboard/manifest.json's "api": "plugin_api.py" entry
(read by web_server._discover_dashboard_plugins()) — NOT by this file's presence.
Loaded flat via spec_from_file_location — NO relative imports. sys.path injection below.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import sys
from pathlib import Path
from contextlib import closing

_PLUGIN_DIR = Path(__file__).resolve().parent.parent   # plugins/hermes-switch-ui/
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
import _state
import _knowledge
import _version_compat

log = logging.getLogger(__name__)
_PLUGIN_NAME = "hermes-switch-ui"
_VERSION = _version_compat.PLUGIN_VERSION


def _require_auth(request: Request) -> None:
    """Defense-in-depth behind the global dashboard auth middleware.

    Delegates to web_server._require_token; fails CLOSED if it cannot be imported.
    Honors the token-auth seam (request.state.token_authenticated).
    """
    if getattr(request.state, "token_authenticated", False):
        return
    try:
        from hermes_cli.web_server import _require_token
    except ImportError:
        raise HTTPException(status_code=503, detail="auth backend unavailable")
    _require_token(request)


router = APIRouter()


async def _read_capped_json(request: Request) -> dict:
    """Read and parse request body, enforcing MAX_BODY_BYTES cap.

    Body cap is applied to raw bytes BEFORE JSON parsing so oversized payloads
    are rejected before any deserialization work (Codex review requirement).
    Returns parsed dict.
    Raises HTTPException 413 on oversized body, 422 on invalid JSON.
    """
    raw = await request.body()
    if len(raw) > _state.MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Body too large")
    try:
        return json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid JSON")


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.get("/connection", dependencies=[Depends(_require_auth)])
def connection_info():
    """Return backend connection parameters for SwitchUI.

    backend -> frontend direction.
    Response: { gateway_port, dashboard_port, frontend_port, active_profile,
                enabled_plugins, auth_mode }
    """
    return _knowledge.connection_info()


@router.post("/register", dependencies=[Depends(_require_auth)])
async def register_frontend(request: Request):
    """Accept a live registration manifest from SwitchUI.

    frontend -> backend direction.
    Validates and persists the manifest, stamps last_heartbeat, checks version compat.
    Response: { ok: true, compat: { compatible, warn, plugin_range, frontend_version } }
    """
    payload = await _read_capped_json(request)
    try:
        manifest = _state.validate_manifest(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await run_in_threadpool(_state.save_manifest, manifest)
    compat = _version_compat.check(manifest.get("version"))
    return JSONResponse({"ok": True, "compat": compat})


@router.post("/settings", dependencies=[Depends(_require_auth)])
async def report_settings(request: Request):
    """Accept a settings report from SwitchUI.

    frontend -> backend direction.
    Strips secret-looking keys, validates, and persists.
    Response: { ok: true }
    """
    payload = await _read_capped_json(request)
    try:
        settings = _state.validate_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    await run_in_threadpool(_state.save_settings, settings)
    return JSONResponse({"ok": True})


@router.get("/status", dependencies=[Depends(_require_auth)])
def status():
    """Return TTL-derived running status.

    frontend polls direction.
    Response: { running, last_heartbeat, ttl_seconds, manifest, reported_settings }
    """
    return _state.get_status()


@router.post("/heartbeat", dependencies=[Depends(_require_auth)])
def heartbeat():
    """Accept an explicit heartbeat ping from SwitchUI.

    Stamps last_heartbeat = now so TTL-based running stays true.
    Response: { ok: true }
    """
    _state.touch_heartbeat()
    return JSONResponse({"ok": True})


_CHAIN_DEPTH_CAP = 50  # parent_session_id walks; also the cycle guard


def _project_rollup(state_db: Path, projects_db: Path) -> dict:
    """Count dashboard-visible compression tips and inherit their nearest project binding."""
    from persistence.conversation.sessions import SessionQuery, SessionWindow
    from persistence.core.errors import PersistenceError
    from persistence_assembly import open_persistence_reader

    empty = {"inherited": {}, "owner": {}, "effective": {}, "counts": {}, "listable_total": 0}
    if not state_db.is_file():
        return empty
    try:
        bindings = {}
        if projects_db.is_file():
            with closing(sqlite3.connect(f"{projects_db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
                bindings = dict(conn.execute(
                    "SELECT b.session_id, b.project_id FROM project_sessions b "
                    "JOIN projects p ON p.id = b.project_id"))
        with open_persistence_reader(state_db, check_drift=True) as store:
            entries = store.sessions.list_sessions(SessionQuery(), SessionWindow(limit=None), compact_rows=True)
            out = {**empty, "listable_total": len(entries)}
            # Listing projections mix the tip's display fields with the root's lineage fields.
            # Only unprojected entries are physical records suitable for ancestry traversal.
            cache = {entry.session.session_id: entry.session for entry in entries
                     if entry.lineage_root_id is None}

            def session(sid):
                if sid not in cache:
                    cache[sid] = store.sessions.get(sid)
                return cache[sid]

            for entry in entries:
                tip = entry.session.session_id
                current = session(tip)
                if current is None:
                    continue
                crossed = False
                seen = set()
                for depth in range(_CHAIN_DEPTH_CAP + 1):
                    if current.session_id in seen:
                        break
                    seen.add(current.session_id)
                    pid = bindings.get(current.session_id)
                    if pid:
                        out["effective"][tip] = pid
                        out["counts"][pid] = out["counts"].get(pid, 0) + 1
                        if depth:
                            out["owner"][tip] = current.session_id
                            if crossed:
                                out["inherited"][tip] = pid
                        break
                    if (depth == _CHAIN_DEPTH_CAP or not current.parent_session_id
                            or current.model_config.get("_reset_from") is not None):
                        break
                    parent = session(current.parent_session_id)
                    if parent is None:
                        break
                    # Legacy resets lacked a marker but retained the exact routing key.
                    if (parent.end_reason in {"session_reset", "session_switch", "idle", "daily", "suspended",
                                              "resume_pending_expired"}
                            and current.session_key and current.session_key == parent.session_key):
                        break
                    crossed |= not store.lineage.is_compression_child(current)
                    current = parent
            return out
    except (sqlite3.Error, OSError, PersistenceError) as exc:
        log.warning("project-map rollup failed: %s", exc)
        return empty


@router.get("/project-map", dependencies=[Depends(_require_auth)])
def project_map(request: Request, profile: str | None = None):
    """Return all projects + session->project bindings for one profile in one call.

    Read-only: a missing projects.db yields an empty map (never created on read).
    Named profiles must have a live profile identity; stray projects.db files and
    tombstoned profiles return 404 rather than falling back to the current profile.
    Response: { version, projects: [{id,slug,name,icon,color,archived,board_slug}],
                sessions: {session_id: project_id} (explicit + inherited from the parent chain),
                inherited: {session_id: true}, binding_owner: {session_id: bound ancestor id},
                counts: {project_id: listable sessions},
                listable: [filed listable tip ids — the rows behind counts],
                listable_total, unfiled }; ETag + 304 on If-None-Match.
    """
    try:
        from hermes_cli import projects_db
        from hermes_cli.profiles import get_profile_dir, normalize_profile_name, profile_exists
    except ImportError:
        raise HTTPException(status_code=503, detail="projects backend unavailable")

    name = (profile or "").strip()
    if not name or name == "current":
        db_path = projects_db.projects_db_path()
    else:
        try:
            name = normalize_profile_name(name)
            db_path = get_profile_dir(name) / "projects.db"  # ValueError on unsafe names
            if not profile_exists(name):
                raise HTTPException(status_code=404, detail=f"profile not found: {name}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    projects: list = []
    sessions: dict = {}
    if db_path.is_file():
        with projects_db.connect_closing(db_path=db_path) as conn:
            for r in conn.execute(
                "SELECT id, slug, name, icon, color, archived, board_slug FROM projects "
                "ORDER BY archived, name COLLATE NOCASE"
            ):
                projects.append({
                    "id": r["id"], "slug": r["slug"], "name": r["name"], "icon": r["icon"],
                    "color": r["color"], "archived": bool(r["archived"]), "board_slug": r["board_slug"],
                })
            sessions = {
                r["session_id"]: r["project_id"]
                for r in conn.execute("SELECT session_id, project_id FROM project_sessions")
            }

    rollup = _project_rollup(db_path.parent / "state.db", db_path)
    sessions.update(rollup["effective"])
    counts, listable_total = rollup["counts"], rollup["listable_total"]
    payload = {
        "version": _VERSION, "projects": projects, "sessions": sessions,
        "inherited": {sid: True for sid in rollup["inherited"]},
        "binding_owner": rollup["owner"], "counts": counts,
        "listable_total": listable_total, "unfiled": max(0, listable_total - sum(counts.values())),
        # Filed listable tips (exactly the rows behind ``counts``), so clients can fetch a
        # folder's missing rows without re-deriving which chain segment the list shows.
        "listable": sorted(rollup["effective"]),
    }
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    etag = '"' + hashlib.sha1(body.encode()).hexdigest() + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    inm = request.headers.get("if-none-match", "")
    if inm.strip() == "*" or etag in (t.strip().removeprefix("W/") for t in inm.split(",")):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
