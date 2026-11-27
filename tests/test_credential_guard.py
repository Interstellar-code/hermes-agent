"""Credential guards protect real I/O even after Copilot left the core."""

from __future__ import annotations

import subprocess
import urllib.request
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("command", [
    ["gh", "auth", "token"],
    ["/usr/local/bin/gh", "--hostname", "github.com", "auth", "token"],
    ["C:\\Program Files\\GitHub CLI\\gh.exe", "auth", "token"],
    "gh auth token",
])
def test_gh_cli_token_shellout_is_blocked_by_default(command):
    """Neither plugins nor core callers may read the developer's gh token."""
    with pytest.raises(RuntimeError, match="credential guard"):
        subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize("url", [
    "https://api.github.com/copilot_internal/v2/token",
    "https://github.com/login/device/code",
    "https://github.com/login/oauth/access_token",
])
def test_copilot_oauth_endpoint_is_blocked(url):
    with pytest.raises(RuntimeError, match="credential guard"):
        urllib.request.urlopen(urllib.request.Request(url), timeout=0.01)


def test_guard_does_not_block_unrelated_urlopen_traffic(monkeypatch):
    """An unrelated request reaches the transport, without using the network."""
    response = Mock()
    transport = Mock(return_value=response)
    monkeypatch.setattr(urllib.request, "_opener", Mock(open=transport))
    request = urllib.request.Request("https://api.github.com/repos/octocat/hello-world")
    assert urllib.request.urlopen(request, timeout=0.01) is response
    transport.assert_called_once()


def test_explicit_subprocess_fake_can_exercise_credential_consumers(monkeypatch):
    """Boundary tests opt out with a fake, never a restored real gh probe."""
    process = Mock()
    fake = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", fake)
    assert subprocess.Popen(["gh", "auth", "token"]) is process
    fake.assert_called_once_with(["gh", "auth", "token"])
