"""Finish an already-applied strict source update through the package manager."""

import subprocess
import sys


def _run_post_source_refresh(*, restart_after: bool = False) -> int:
    """Sync dependencies and build source products without changing Git state."""
    from hermes_cli.config import get_project_root
    from hermes_cli.source_completion import main as complete_source
    from pm.client import sync_venv
    from pm.extras import first_generation_selection

    root = get_project_root()
    try:
        sync_venv(extras=first_generation_selection(root), explicit=True, project_root=root)
        result = complete_source(["--source", str(root), "--finish-update"])
        if result:
            return result
        if restart_after:
            return subprocess.run(
                [sys.executable, "-m", "hermes_cli.main", "gateway", "restart", "--all"],
                cwd=root, check=False).returncode
        return 0
    except Exception as exc:
        print(f"✗ Post-update refresh failed: {exc}")
        return 1
