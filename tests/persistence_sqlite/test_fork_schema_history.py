"""Physical layouts from the independently deployed fork and upstream branches."""

import sqlite3

from persistence.sqlite._schema_ddl import SCHEMA_SQL
from persistence.sqlite.admin._schema_history import (
    _apply, current_declared_columns, declared_snapshots, reachable_physical_layouts,
)


def _reachable(layout):
    # Prefix pruning keeps the historical graph bounded to this one layout.
    return layout in reachable_physical_layouts(
        "sessions", lambda candidate, _: layout[:len(candidate)] == candidate)


def test_fresh_and_upgraded_branch_layouts_remain_recoverable():
    upstream = declared_snapshots("sessions")
    fork = list(upstream[26])
    _apply(fork, (("+", "handoff_requested_at", "handoff_error"),))
    fork_one = tuple(fork)
    _apply(fork, (("+", "handoff_target", "handoff_requested_at"),))
    fork_two = tuple(fork)
    current = current_declared_columns("sessions")
    for shipped in (upstream[26], upstream[27], upstream[33], fork_one, fork_two):
        assert _reachable(shipped)
        upgraded = shipped + tuple(column for column in current if column not in shipped)
        assert _reachable(upgraded)
    # A database created before the fork appended its columns rather than inserting them.
    old = upstream[25]
    # A pre-merge upstream fresh store never had fork columns inserted into
    # its declaration. Neither branch may erase the other's historical order.
    assert "handoff_target" not in upstream[33]
    assert "transport_profile" not in fork_two
    assert current.index("handoff_target") == current.index("handoff_requested_at") + 1
    fork_upgrade = old + tuple(column for column in fork_two if column not in old)
    assert _reachable(fork_upgrade)
    assert _reachable(fork_upgrade + tuple(column for column in current if column not in fork_upgrade))


def test_history_current_declaration_matches_sqlite_schema():
    with sqlite3.connect(":memory:") as conn:
        conn.executescript(SCHEMA_SQL)
        actual = tuple(row[1] for row in conn.execute("PRAGMA table_info(sessions)"))
    assert current_declared_columns("sessions") == actual
