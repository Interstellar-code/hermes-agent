"""Reasoning visibility is session-scoped unless --global persists the local default.

The persisted CLI override must win over the shared display default on reload,
without changing other platforms. Full/clamp still always persist (#225/#226).
"""

import hermes_yaml as yaml
import pytest

from gateway.display_config import local_display_config, resolve_display_setting
from hermes_cli.cli_commands_mixin import CLICommandsMixin


class _Stub(CLICommandsMixin):
    def __init__(self):
        self.reasoning_config = None
        self.show_reasoning = True
        self.reasoning_full = False
        self.agent = None

    def _current_reasoning_callback(self):
        return None


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    import cli

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_CONFIG_BACKEND", "file")
    monkeypatch.setattr(cli, "get_hermes_home", lambda: tmp_path)
    path = tmp_path / "config.yaml"
    path.write_text("display:\n  show_reasoning: true\n  reasoning_full: false\n")
    return path


@pytest.mark.parametrize(("command", "visible"), [("hide", False), ("show", True)])
def test_visibility_without_global_only_changes_session(config_path, command, visible):
    before = config_path.read_bytes()
    s = _Stub()
    s.show_reasoning = not visible

    s._handle_reasoning_command(f"/reasoning {command}")

    assert s.show_reasoning is visible
    assert config_path.read_bytes() == before


@pytest.mark.parametrize(("command", "visible"), [("hide", False), ("show", True)])
def test_global_visibility_survives_reload_without_changing_other_platforms(
    config_path, command, visible
):
    # An existing local override must also be replaceable: writing only the shared
    # default would leave the CLI reading its old, higher-precedence value.
    config_path.write_text(yaml.safe_dump({"display": {
        "show_reasoning": not visible,
        "platforms": {"cli": {"show_reasoning": not visible}},
    }}))
    s = _Stub()
    s.show_reasoning = not visible

    s._handle_reasoning_command(f"/reasoning {command} --global")

    saved = yaml.safe_load(config_path.read_text())
    assert s.show_reasoning is visible
    # CLIInitMixin._init_display_options uses this overlay at startup.
    assert local_display_config(saved["display"])["show_reasoning"] is visible
    assert resolve_display_setting(saved, "cli", "show_reasoning") is visible
    assert saved["display"]["show_reasoning"] is not visible
    assert resolve_display_setting(saved, "telegram", "show_reasoning") is not visible


def test_full_saves_without_global(config_path):
    s = _Stub()

    s._handle_reasoning_command("/reasoning full")

    assert s.reasoning_full is True
    saved = yaml.safe_load(config_path.read_text())
    assert local_display_config(saved["display"])["reasoning_full"] is True
