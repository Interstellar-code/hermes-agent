"""Guard the four core seams mcp_lazy depends on.

These live in core files, not in the plugin, so every upstream tree adoption
drops them and the plugin then loads, registers, and silently no-ops. That has
happened three times: v0.16 (fixed in 4b1608e33), v0.17 (fixed in 7849f82415,
misattributed to OAuth in #149), and v0.19.

The failure mode is invisible without this test — the plugin imports fine, the
hook registers fine, and every auto-promote path just quietly returns None.
"""
import inspect

import pytest

from hermes_cli.plugins import VALID_HOOKS, get_plugin_manager, invoke_hook


def test_transform_tools_is_a_known_hook():
    # Cosmetic on its own (register_hook stores unknown names and only warns),
    # but its absence is the signal that an adoption dropped the seam.
    assert "transform_tools" in VALID_HOOKS


def test_transform_tools_dispatches_with_the_agent_kwarg():
    seen = []
    get_plugin_manager()._hooks.setdefault("transform_tools", []).append(
        lambda **kw: seen.append(kw) or None
    )
    try:
        invoke_hook("transform_tools", tools=[{"name": "t"}], agent=object(), api_messages=[])
    finally:
        get_plugin_manager()._hooks["transform_tools"].pop()
    assert seen, "invoke_hook('transform_tools') dispatched to nothing"
    assert "agent" in seen[0], f"agent kwarg not passed through: {sorted(seen[0])}"


def test_build_api_request_fires_transform_tools_before_cache_decoration(monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace

    from agent import conversation_loop, prompt_cache_clock, turn_api_request as tar
    from hermes_cli import middleware, plugins

    canonical = [{"type": "function", "function": {"name": "full_tool"}}]
    original = deepcopy(canonical)
    transformed = [{"type": "function", "function": {"name": "stub_tool"}}]
    decorated = [{**transformed[0], "cache_control": {"type": "ephemeral"}}]
    messages = [{"role": "user", "content": "hello"}]
    events = []

    def hook(name, **kwargs):
        events.append(("hook", name, kwargs))
        return [transformed]

    def decorate(agent, api_messages, *, system_message, moa_prepared, tools_for_api):
        events.append(("decorate", tools_for_api))
        return api_messages, moa_prepared, decorated

    def build_kwargs(api_messages, **kwargs):
        events.append(("kwargs", api_messages, kwargs))
        return {"messages": api_messages, "tools": kwargs.get("tools_for_api", canonical)}

    agent = SimpleNamespace(
        tools=canonical, _reset_stream_delivery_tracking=lambda: None,
        _reapply_reasoning_echo_for_provider=lambda messages: None,
        _build_api_kwargs=build_kwargs, api_mode="chat_completions",
        _empty_content_retries=0, session_id="session", platform="test",
        model="model", provider="provider", base_url="https://example.invalid",
    )
    monkeypatch.setattr(plugins, "invoke_hook", hook)
    monkeypatch.setattr(conversation_loop, "_redecorate_prompt_cache_for_provider", decorate)
    monkeypatch.setattr(tar, "cancel_prompt_cache_warming", lambda *args: None)
    monkeypatch.setattr(tar, "strip_images_for_rejecting_model", lambda *args: None)
    monkeypatch.setattr(tar, "observe_request_tools", lambda *args: None)
    monkeypatch.setattr(tar, "sanitize_outbound_kwargs", lambda *args: None)
    monkeypatch.setattr(tar, "_fire_pre_api_request_hook", lambda *args, **kwargs: None)
    monkeypatch.setattr(tar, "env_var_enabled", lambda name: False)
    monkeypatch.setattr(prompt_cache_clock, "record_attempt_sent", lambda *args: None)
    monkeypatch.setattr(middleware, "apply_llm_request_middleware", lambda payload, **kwargs:
                        SimpleNamespace(payload=payload, original_payload=dict(payload), trace=[]))

    built = tar.build_api_request(
        agent, api_messages=messages, _moa_prepared_request=None, tools_for_api=canonical,
        system_message=None, messages=messages, original_user_message="hello",
        approx_tokens=0, total_chars=5, retry_count=0, api_call_count=1,
        api_request_id="request", api_start_time=0, effective_task_id="task", turn_id="turn",
    )

    assert events == [
        ("hook", "transform_tools", {"tools": canonical, "agent": agent, "api_messages": messages}),
        ("decorate", transformed),
        ("kwargs", messages, {"tools_for_api": decorated}),
    ]
    assert built.tools_for_api == decorated
    assert built.api_kwargs["tools"] == decorated
    assert agent.tools is canonical
    assert canonical == original


def test_usage_observer_registry_exists():
    # plugins/mcp_lazy/baseline_patch.py hooks into this.
    from agent import usage_pricing

    assert hasattr(usage_pricing, "register_usage_observer")
    assert hasattr(usage_pricing, "unregister_usage_observer")


def test_mcp_lazy_config_keys_validate():
    from hermes_cli.config import validate_config_structure

    src = inspect.getsource(validate_config_structure)
    assert "lazy_loading" in src and "discovery_mode" in src


def test_transform_tools_sets_the_contextvar_pre_tool_call_reads(monkeypatch):
    from plugins.mcp_lazy import hook_impl

    class _Agent:  # fails open unless lazy mode is on AND the agent has a session
        session_id = "seam-check"
        tools: list = []

    agent = _Agent()
    monkeypatch.setattr(hook_impl, "_load_root", lambda *a, **k: {"mcp": {"lazy_loading": True}})
    hook_impl.transform_tools(tools=[{"name": "t"}], agent=agent, api_messages=[])

    assert hook_impl._current_agent_var.get(None) is agent, \
        "transform_tools did not set _current_agent_var — every auto-promote path no-ops"


def test_pre_tool_call_seam_is_wired_into_dispatch():
    # Upstream 0.19 renamed get_pre_tool_call_block_message -> resolve_pre_tool_block.
    # Checking for the old name yields a false "deleted" reading; check behaviour.
    from hermes_cli import plugins

    assert hasattr(plugins, "resolve_pre_tool_block")

    called = {}

    def _hook(**_kw):
        called["hit"] = True
        return {"action": "block", "message": "nope"}

    get_plugin_manager()._hooks.setdefault("pre_tool_call", []).append(_hook)
    try:
        msg = plugins.resolve_pre_tool_block("some_tool", {})
    finally:
        get_plugin_manager()._hooks["pre_tool_call"].pop()

    assert called.get("hit"), "resolve_pre_tool_block never invoked the pre_tool_call hook"
    assert msg == "nope", f"raw-dict block directive not honored, got {msg!r}"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
