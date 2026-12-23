"""
Integration tests for the journal-cleanup task through the real CLI.

Drives the registered task end to end: real `AppContext`, real config/state I/O, and the
real task lifecycle — only the task module's OS-boundary helpers are stubbed:

- `check_command_exists` (journalctl availability)
- `is_journal_persistent` (whether `/var/log/journal` exists)
- `get_journal_disk_usage` (reads `journalctl --disk-usage`)
- `ensure_sudo_credentials` (the interactive sudo pre-warm)
- `vacuum_journal` (the privileged `journalctl --rotate --vacuum-time=...d`)

No real journal is touched and no real sudo or journalctl process ever runs.
"""

from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from tomlkit import dumps, parse
from typer.testing import CliRunner

from archcare.cli.app import app
from archcare.utils.system import CommandResult, format_bytes
from tests.integration.conftest import clean_output, task_state

runner = CliRunner()

_MODULE = "archcare.tasks.journal_cleanup"
_MIB = 1024 * 1024
_BEFORE = 500 * _MIB
_AFTER = 100 * _MIB
_THRESHOLD_MIB = 100
_VACUUM_DAYS = 14
# One usage measurement in `should_run()` and one after the vacuum in `execute()`.
_MEASUREMENTS_PER_RUN = 2


def _cmd_result(*, success: bool = True, stderr: str = "") -> CommandResult:
    return CommandResult(
        command=f"journalctl --rotate --vacuum-time={_VACUUM_DAYS}d",
        returncode=0 if success else 1,
        stdout="",
        stderr=stderr,
        success=success,
    )


def _write_journal_settings(
    archcare_home: Path,
    *,
    vacuum_days: int = _VACUUM_DAYS,
    rotate_first: bool = True,
    min_usage_mb: int = _THRESHOLD_MIB,
) -> None:
    """
    Set the `[journal_cleanup]` settings in the generated `settings.toml`.

    `setup config` already writes a `[journal_cleanup]` table, so the existing section is
    updated in place instead of appending a duplicate table header.
    """
    settings_file = archcare_home / ".config/archcare/settings.toml"
    doc = parse(settings_file.read_text())
    section = doc["journal_cleanup"]
    section["vacuum_days"] = vacuum_days
    section["rotate_first"] = rotate_first
    section["min_usage_mb"] = min_usage_mb
    settings_file.write_text(dumps(doc))


def _assert_no_live_progress(mock_progress) -> None:
    """The task never starts a bar/spinner, advances, or pauses a live display."""
    progress = mock_progress.return_value
    progress.start.assert_not_called()
    progress.spinner.assert_not_called()
    progress.pause.assert_not_called()
    progress.advance.assert_not_called()
    # `BaseTask.run()` always finalizes in its `finally` block; stop alone is allowed.
    progress.stop.assert_called_once()


@dataclass
class _JournalMocks:
    """The task-module OS-boundary stubs, exposed for call assertions."""

    check_command_exists: MagicMock
    is_journal_persistent: MagicMock
    get_journal_disk_usage: MagicMock
    ensure_sudo_credentials: MagicMock
    vacuum_journal: MagicMock


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def configured_app(archcare_home: Path) -> None:
    """Initialize the app config and pin the journal-cleanup settings for every test."""
    runner.invoke(app, ["setup", "config"])
    _write_journal_settings(archcare_home)


@pytest.fixture(autouse=True)
def journal_mocks(mocker) -> _JournalMocks:
    """
    Stub only the five OS-boundary helpers the task imports by name.

    Defaults describe a persistent journal at 500 MiB, a satisfied sudo pre-warm, and a
    successful vacuum. Individual tests override the behavior they exercise.
    """
    return _JournalMocks(
        check_command_exists=mocker.patch(f"{_MODULE}.check_command_exists", return_value=True),
        is_journal_persistent=mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True),
        get_journal_disk_usage=mocker.patch(
            f"{_MODULE}.get_journal_disk_usage", return_value=_BEFORE
        ),
        ensure_sudo_credentials=mocker.patch(
            f"{_MODULE}.ensure_sudo_credentials", return_value=True
        ),
        vacuum_journal=mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_cmd_result()),
    )


# ---------------------------------------------------------------------------
# Success path
# ---------------------------------------------------------------------------


class TestJournalCleanupRun:
    def test_run_force_succeeds_and_reports_freed_space(
        self, archcare_home: Path, journal_mocks: _JournalMocks
    ):
        """A run above threshold vacuums, prints the freed size, and records success."""
        journal_mocks.get_journal_disk_usage.side_effect = [_BEFORE, _AFTER]

        result = runner.invoke(app, ["task", "run", "journal-cleanup", "--force", "--verbose"])

        assert result.exit_code == 0
        output = clean_output(result.output)
        assert "SUCCESS" in output
        assert "Journal cleanup completed successfully" in output
        assert f"Retention: {_VACUUM_DAYS} days" in output
        assert "Rotated active journal: yes" in output
        assert f"{format_bytes(_BEFORE)} -> {format_bytes(_AFTER)}" in output
        assert f"({format_bytes(_BEFORE - _AFTER)} freed)" in output
        # Pin the literal wording/units a user reads: 500 MB -> 100 MB = 400 MB freed.
        assert "500.00 MB -> 100.00 MB (400.00 MB freed)" in output

        assert journal_mocks.get_journal_disk_usage.call_count == _MEASUREMENTS_PER_RUN
        journal_mocks.ensure_sudo_credentials.assert_called_once()
        journal_mocks.vacuum_journal.assert_called_once_with(_VACUUM_DAYS, rotate=True)

        state = task_state(archcare_home, "journal-cleanup")
        assert state["last_status"] == "success"
        assert state["next_due"] is not None
        assert state.get("skip_reason") is None


# ---------------------------------------------------------------------------
# Skip paths
# ---------------------------------------------------------------------------


class TestJournalCleanupSkip:
    @pytest.mark.parametrize("force_args", [(), ("--force",)], ids=["without-force", "with-force"])
    def test_below_threshold_skips_with_no_work_needed(
        self,
        archcare_home: Path,
        journal_mocks: _JournalMocks,
        force_args: list[str],
    ):
        """Below-threshold usage skips with or without `--force` and schedules next_due."""
        journal_mocks.get_journal_disk_usage.return_value = 50 * _MIB

        result = runner.invoke(app, ["task", "run", "journal-cleanup", *force_args])

        assert result.exit_code == 0
        output = clean_output(result.output)
        assert "SKIPPED" in output
        assert f"below the {_THRESHOLD_MIB} MiB threshold" in output
        journal_mocks.ensure_sudo_credentials.assert_not_called()
        journal_mocks.vacuum_journal.assert_not_called()

        state = task_state(archcare_home, "journal-cleanup")
        assert state["last_status"] == "skipped"
        assert state["skip_reason"] == "no_work_needed"
        assert state["next_due"] is not None

    def test_volatile_storage_skips_with_no_work_needed(
        self, archcare_home: Path, journal_mocks: _JournalMocks
    ):
        """Without a persistent journal directory there is nothing to vacuum."""
        journal_mocks.is_journal_persistent.return_value = False

        result = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert result.exit_code == 0
        output = clean_output(result.output)
        assert "SKIPPED" in output
        assert "volatile" in output
        journal_mocks.get_journal_disk_usage.assert_not_called()
        journal_mocks.ensure_sudo_credentials.assert_not_called()
        journal_mocks.vacuum_journal.assert_not_called()

        state = task_state(archcare_home, "journal-cleanup")
        assert state["last_status"] == "skipped"
        assert state["skip_reason"] == "no_work_needed"
        assert state["next_due"] is not None

    def test_missing_journalctl_skips_with_dependency_failed(
        self, archcare_home: Path, journal_mocks: _JournalMocks
    ):
        """A missing `journalctl` fails the pre-check before any measurement or vacuum."""
        journal_mocks.check_command_exists.return_value = False

        result = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert result.exit_code == 0
        output = clean_output(result.output)
        assert "SKIPPED" in output
        assert "Pre-check failed:" in output
        assert "journalctl command not found" in output
        journal_mocks.is_journal_persistent.assert_not_called()
        journal_mocks.get_journal_disk_usage.assert_not_called()
        journal_mocks.vacuum_journal.assert_not_called()

        state = task_state(archcare_home, "journal-cleanup")
        assert state["last_status"] == "skipped"
        assert state["skip_reason"] == "dependency_failed"
        assert state["next_due"] is not None


# ---------------------------------------------------------------------------
# Failure paths
# ---------------------------------------------------------------------------


class TestJournalCleanupFailures:
    def test_declined_sudo_fails_and_never_calls_vacuum(
        self, archcare_home: Path, journal_mocks: _JournalMocks
    ):
        """A declined sudo prompt aborts before the privileged vacuum is launched."""
        journal_mocks.ensure_sudo_credentials.return_value = False

        result = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert result.exit_code == 1
        output = clean_output(result.output)
        assert "FAILURE" in output
        assert "Could not obtain sudo credentials" in output
        journal_mocks.ensure_sudo_credentials.assert_called_once()
        journal_mocks.vacuum_journal.assert_not_called()

        state = task_state(archcare_home, "journal-cleanup")
        assert state["last_status"] == "failure"
        assert state["last_error"] == "sudo credentials declined"
        assert state["next_due"] is not None

    def test_vacuum_failure_after_success_exits_one_and_preserves_next_due(
        self, archcare_home: Path, journal_mocks: _JournalMocks
    ):
        """A failed vacuum after a prior success does not slide the schedule forward."""
        journal_mocks.get_journal_disk_usage.side_effect = [_BEFORE, _AFTER]
        first = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert first.exit_code == 0
        success_state = task_state(archcare_home, "journal-cleanup")
        assert success_state["last_status"] == "success"
        next_due_after_success = success_state["next_due"]
        assert next_due_after_success is not None

        journal_mocks.get_journal_disk_usage.side_effect = None
        journal_mocks.get_journal_disk_usage.return_value = _BEFORE
        journal_mocks.vacuum_journal.return_value = _cmd_result(
            success=False, stderr="Failed to rotate journal"
        )

        second = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert second.exit_code == 1
        output = clean_output(second.output)
        assert "FAILURE" in output
        assert "Journal cleanup failed: Failed to rotate journal" in output

        state = task_state(archcare_home, "journal-cleanup")
        assert state["last_status"] == "failure"
        assert state["next_due"] == next_due_after_success
        assert state["last_error"] == "Failed to rotate journal"


# ---------------------------------------------------------------------------
# Progress reporting
# ---------------------------------------------------------------------------


class TestJournalCleanupProgressReporting:
    def test_success_path_never_starts_a_live_display(
        self, mock_progress, journal_mocks: _JournalMocks
    ):
        journal_mocks.get_journal_disk_usage.side_effect = [_BEFORE, _AFTER]

        result = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert result.exit_code == 0
        _assert_no_live_progress(mock_progress)

    def test_failure_path_never_starts_a_live_display(
        self, mock_progress, journal_mocks: _JournalMocks
    ):
        journal_mocks.ensure_sudo_credentials.return_value = False

        result = runner.invoke(app, ["task", "run", "journal-cleanup", "--force"])

        assert result.exit_code == 1
        _assert_no_live_progress(mock_progress)
