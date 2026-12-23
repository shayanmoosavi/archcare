"""Unit tests for journal utility functions."""

from pathlib import Path

import pytest

from archcare.utils.journal import (
    get_journal_disk_usage,
    is_journal_persistent,
    parse_journal_size,
    vacuum_journal,
)
from archcare.utils.system import CommandOptions, CommandResult

_MODULE = "archcare.utils.journal"


def _result(
    *,
    command: str = "journalctl",
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    success: bool = True,
) -> CommandResult:
    return CommandResult(
        command=command,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        success=success,
    )


# ---------------------------------------------------------------------------
# parse_journal_size
# ---------------------------------------------------------------------------


class TestParseJournalSize:
    @pytest.mark.parametrize(
        ("output", "expected"),
        [
            ("Archived and active journals take up 18.0M in the file system.", 18 * 1024**2),
            ("Archived and active journals take up 0B in the file system.", 0),
            ("Archived and active journals take up 1.5G in the file system.", int(1.5 * 1024**3)),
            (
                "Archived and active journals take up 309.6M in the file system.",
                int(309.6 * 1024**2),
            ),
            ("Archived and active journals take up 2K in the file system.", 2 * 1024),
            ("Archived and active journals take up 1T in the file system.", 1024**4),
        ],
    )
    def test_parses_known_sizes(self, output: str, expected: int):
        assert parse_journal_size(output) == expected

    @pytest.mark.parametrize(
        "output",
        [
            "",
            "garbage",
            "take up lots of bytes",
            "take up 12.5X in the file system",
            "take up M in the file system",
        ],
    )
    def test_returns_none_for_unparsable_input(self, output: str):
        assert parse_journal_size(output) is None


# ---------------------------------------------------------------------------
# get_journal_disk_usage
# ---------------------------------------------------------------------------


class TestGetJournalDiskUsage:
    def test_runs_unprivileged_disk_usage_and_parses(self, mocker):
        mock_run = mocker.patch(
            f"{_MODULE}.run_command",
            return_value=_result(
                stdout="Archived and active journals take up 309.6M in the file system."
            ),
        )

        usage = get_journal_disk_usage()

        mock_run.assert_called_once_with(["journalctl", "--disk-usage"])
        assert usage == int(309.6 * 1024**2)

    def test_returns_none_when_command_fails(self, mocker):
        mocker.patch(
            f"{_MODULE}.run_command",
            return_value=_result(returncode=1, stderr="journalctl unavailable", success=False),
        )

        assert get_journal_disk_usage() is None

    def test_returns_none_when_output_does_not_parse(self, mocker):
        mocker.patch(
            f"{_MODULE}.run_command",
            return_value=_result(stdout="unrecognized output"),
        )

        assert get_journal_disk_usage() is None


# ---------------------------------------------------------------------------
# is_journal_persistent
# ---------------------------------------------------------------------------


class TestIsJournalPersistent:
    def test_returns_true_when_directory_exists(self, tmp_path: Path):
        journal_dir = tmp_path / "journal"
        journal_dir.mkdir()

        assert is_journal_persistent(journal_dir) is True

    def test_returns_false_when_directory_missing(self, tmp_path: Path):
        assert is_journal_persistent(tmp_path / "missing") is False

    def test_returns_false_when_path_is_a_file(self, tmp_path: Path):
        file_path = tmp_path / "journal"
        file_path.write_text("not a directory")

        assert is_journal_persistent(file_path) is False


# ---------------------------------------------------------------------------
# vacuum_journal
# ---------------------------------------------------------------------------


class TestVacuumJournal:
    def test_vacuum_with_rotate_default(self, mocker):
        mock_sudo = mocker.patch(f"{_MODULE}.run_command_with_sudo", return_value=_result())

        result = vacuum_journal(7)

        mock_sudo.assert_called_once_with(
            ["journalctl", "--rotate", "--vacuum-time=7d"],
            options=CommandOptions(timeout=300),
        )
        assert result.success is True

    def test_vacuum_without_rotate(self, mocker):
        mock_sudo = mocker.patch(f"{_MODULE}.run_command_with_sudo", return_value=_result())

        vacuum_journal(30, rotate=False)

        mock_sudo.assert_called_once_with(
            ["journalctl", "--vacuum-time=30d"],
            options=CommandOptions(timeout=300),
        )

    def test_returns_sudo_command_result(self, mocker):
        expected = _result(
            returncode=1,
            stderr="permission denied",
            success=False,
        )
        mocker.patch(f"{_MODULE}.run_command_with_sudo", return_value=expected)

        assert vacuum_journal(1) is expected
