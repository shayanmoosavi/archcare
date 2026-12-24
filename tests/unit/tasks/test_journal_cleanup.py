"""
Unit tests for `JournalCleanupTask` (tasks/journal_cleanup.py).

Covers the command prerequisite, all five `should_run()` branches (volatile storage, disabled
threshold gate, below-threshold skip, above-threshold run, unreadable usage), and the sudo-bound
`execute()` path: pre-warm first, declined prompt launching nothing, cached usage reuse, success
details with clamped freed bytes, rotation disabled, vacuum failure, and unreadable post-vacuum
measurement still succeeding. No progress display is ever started.
"""

from collections.abc import Callable, Iterator
from unittest.mock import MagicMock

import pytest

from archcare.config import AppSettings, SkipReason, TaskConfig
from archcare.config.models import JournalCleanupSettings
from archcare.core import JournalCleanupDetails, TaskDependencies
from archcare.core.progress import TaskProgress
from archcare.tasks.journal_cleanup import JournalCleanupTask
from archcare.utils.system import CommandResult

from .conftest import PromptGuardLedger, bind_guard_progress

_MODULE = "archcare.tasks.journal_cleanup"
_MIB = 1024 * 1024
# One measurement before the vacuum and one after it.
_MEASUREMENTS_PER_RUN = 2
# Realistic `journalctl --disk-usage` output seeded for the guard certifying the real parser.
_GUARD_LOG_LINE = "Archived and active journals take up 309.6M in the file system."
# `parse_journal_size("... take up 309.6M ...")` — int(309.6 * 1024**2).
_GUARD_USAGE_BYTES = 324_639_129
_GUARD_VACUUM_DAYS = 14
# The credential pre-warm and the vacuum are the run's only guarded launches.
_GUARDED_LAUNCHES_PER_RUN = 2

pytestmark = pytest.mark.usefixtures("no_task_logging")


type JournalTaskFactory = Callable[..., JournalCleanupTask]


def _result(
    *,
    command: str = "sudo journalctl",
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


@pytest.fixture
def journal_config() -> TaskConfig:
    return TaskConfig.model_validate(
        {
            "name": "journal-cleanup",
            "type": "automated",
            "frequency": 30,
            "description": "Clean old systemd journal logs",
            "enabled": True,
        }
    )


@pytest.fixture
def make_task(journal_config: TaskConfig) -> JournalTaskFactory:
    """Build a task with real settings overridden per test."""

    def _make(
        *,
        deps: TaskDependencies | None = None,
        **journal_settings,
    ) -> JournalCleanupTask:
        settings = AppSettings(
            user=None,
            journal_cleanup=JournalCleanupSettings(**journal_settings),
        )
        return JournalCleanupTask(config=journal_config, settings=settings, deps=deps)

    return _make


class TestPreCheck:
    def test_passes_when_journalctl_exists(self, make_task: JournalTaskFactory, mocker):
        mocker.patch(f"{_MODULE}.check_command_exists", return_value=True)
        task = make_task()

        assert task.pre_check() == (True, "")

    def test_fails_when_journalctl_missing(self, make_task: JournalTaskFactory, mocker):
        mock_exists: MagicMock = mocker.patch(f"{_MODULE}.check_command_exists", return_value=False)
        task = make_task()

        can_run, reason = task.pre_check()

        assert can_run is False
        assert "journalctl" in reason
        mock_exists.assert_called_once_with("journalctl")


class TestShouldRun:
    def test_skips_on_volatile_storage_without_measuring(
        self, make_task: JournalTaskFactory, mocker
    ):
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=False)
        mock_usage: MagicMock = mocker.patch(f"{_MODULE}.get_journal_disk_usage")
        task = make_task(min_usage_mb=0)

        should_run, reason, skip_reason = task.should_run()

        assert should_run is False
        assert reason
        assert skip_reason is SkipReason.NO_WORK_NEEDED
        mock_usage.assert_not_called()
        assert task._usage_before is None

    def test_zero_threshold_always_runs_and_caches_usage(
        self, make_task: JournalTaskFactory, mocker
    ):
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True)
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", return_value=0)
        task = make_task(min_usage_mb=0)

        assert task.should_run() == (True, "", None)
        assert task._usage_before == 0

    def test_skips_when_usage_below_threshold(self, make_task: JournalTaskFactory, mocker):
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True)
        usage = 50 * _MIB
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", return_value=usage)
        task = make_task(min_usage_mb=100)

        should_run, reason, skip_reason = task.should_run()

        assert should_run is False
        assert reason
        assert skip_reason is SkipReason.NO_WORK_NEEDED
        assert task._usage_before == usage

    def test_runs_when_usage_at_or_above_threshold(self, make_task: JournalTaskFactory, mocker):
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True)
        usage = 100 * _MIB
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", return_value=usage)
        task = make_task(min_usage_mb=100)

        assert task.should_run() == (True, "", None)
        assert task._usage_before == usage

    def test_runs_when_usage_is_unreadable(self, make_task: JournalTaskFactory, mocker):
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True)
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", return_value=None)
        task = make_task(min_usage_mb=100)

        assert task.should_run() == (True, "", None)
        assert task._usage_before is None


class TestExecute:
    def test_success_reuses_cached_usage_and_computes_freed_bytes(
        self, make_task: JournalTaskFactory, mocker
    ):
        before = 500 * _MIB
        after = 200 * _MIB
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True)
        mock_usage: MagicMock = mocker.patch(
            f"{_MODULE}.get_journal_disk_usage", side_effect=[before, after]
        )
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mock_vacuum: MagicMock = mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_result())
        task = make_task(vacuum_days=14, rotate_first=True, min_usage_mb=100)

        assert task.should_run() == (True, "", None)
        result = task.execute()

        assert result.is_success()
        assert result.details == JournalCleanupDetails(
            vacuum_days=14,
            rotated=True,
            usage_before_bytes=before,
            usage_after_bytes=after,
            bytes_freed=300 * _MIB,
        )
        mock_vacuum.assert_called_once_with(14, rotate=True)
        assert mock_usage.call_count == _MEASUREMENTS_PER_RUN

    def test_direct_execute_measures_usage_before_vacuum(
        self, make_task: JournalTaskFactory, mocker
    ):
        before = 300 * _MIB
        after = 100 * _MIB
        mock_usage: MagicMock = mocker.patch(
            f"{_MODULE}.get_journal_disk_usage", side_effect=[before, after]
        )
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_result())
        task = make_task()

        result = task.execute()

        assert result.is_success()
        assert result.details is not None
        assert result.details.usage_before_bytes == before
        assert result.details.usage_after_bytes == after
        assert result.details.bytes_freed == 200 * _MIB
        assert mock_usage.call_count == _MEASUREMENTS_PER_RUN

    def test_rotate_first_false_passes_rotate_and_reports_not_rotated(
        self, make_task: JournalTaskFactory, mocker
    ):
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", side_effect=[200 * _MIB, 100 * _MIB])
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mock_vacuum = mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_result())
        task = make_task(vacuum_days=30, rotate_first=False)

        result = task.execute()

        assert result.is_success()
        assert result.details is not None
        assert result.details.rotated is False
        mock_vacuum.assert_called_once_with(30, rotate=False)

    def test_clamps_freed_bytes_at_zero_when_journal_grows(
        self, make_task: JournalTaskFactory, mocker
    ):
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", side_effect=[100 * _MIB, 120 * _MIB])
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_result())
        task = make_task()

        result = task.execute()

        assert result.is_success()
        assert result.details is not None
        assert result.details.bytes_freed == 0

    def test_unreadable_post_vacuum_measurement_still_succeeds(
        self, make_task: JournalTaskFactory, mocker
    ):
        before = 250 * _MIB
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", side_effect=[before, None])
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_result())
        task = make_task()

        result = task.execute()

        assert result.is_success()
        assert result.details == JournalCleanupDetails(
            vacuum_days=7,
            rotated=True,
            usage_before_bytes=before,
            usage_after_bytes=None,
            bytes_freed=None,
        )

    def test_failed_vacuum_returns_failure(self, make_task: JournalTaskFactory, mocker):
        before = 400 * _MIB
        mock_usage: MagicMock = mocker.patch(
            f"{_MODULE}.get_journal_disk_usage", return_value=before
        )
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mocker.patch(
            f"{_MODULE}.vacuum_journal",
            return_value=_result(returncode=1, stderr="permission denied", success=False),
        )
        task = make_task(vacuum_days=10, rotate_first=True)

        result = task.execute()

        assert result.is_failed()
        assert result.error == "permission denied"
        assert result.details == JournalCleanupDetails(
            vacuum_days=10,
            rotated=True,
            usage_before_bytes=before,
            usage_after_bytes=None,
            bytes_freed=None,
        )
        # Only the pre-vacuum measurement runs; the vacuum failed before any post-measurement.
        assert mock_usage.call_count == 1

    def test_declined_sudo_returns_failure_without_launching_vacuum(
        self, make_task: JournalTaskFactory, mocker
    ):
        mock_usage: MagicMock = mocker.patch(f"{_MODULE}.get_journal_disk_usage")
        mock_sudo: MagicMock = mocker.patch(
            f"{_MODULE}.ensure_sudo_credentials", return_value=False
        )
        mock_vacuum: MagicMock = mocker.patch(f"{_MODULE}.vacuum_journal")
        task = make_task(vacuum_days=14, rotate_first=True)

        result = task.execute()

        assert result.is_failed()
        assert result.details == JournalCleanupDetails(
            vacuum_days=14,
            rotated=False,
            usage_before_bytes=None,
            usage_after_bytes=None,
            bytes_freed=None,
        )
        mock_sudo.assert_called_once()
        mock_vacuum.assert_not_called()
        mock_usage.assert_not_called()

    def test_declined_sudo_preserves_cached_usage_in_details(
        self, make_task: JournalTaskFactory, mocker
    ):
        before = 300 * _MIB
        mocker.patch(f"{_MODULE}.is_journal_persistent", return_value=True)
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", return_value=before)
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=False)
        mock_vacuum = mocker.patch(f"{_MODULE}.vacuum_journal")
        task = make_task()

        task.should_run()
        result = task.execute()

        assert result.is_failed()
        assert result.details is not None
        assert result.details.usage_before_bytes == before
        assert result.details.rotated is False
        mock_vacuum.assert_not_called()

    def test_execute_never_drives_the_progress_display(self, make_task: JournalTaskFactory, mocker):
        progress = MagicMock(spec=TaskProgress)
        deps = TaskDependencies(progress=progress)
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", side_effect=[300 * _MIB, 100 * _MIB])
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mocker.patch(f"{_MODULE}.vacuum_journal", return_value=_result())
        task = make_task(deps=deps)

        result = task.execute()

        assert result.is_success()
        progress.start.assert_not_called()
        progress.spinner.assert_not_called()
        progress.pause.assert_not_called()
        progress.advance.assert_not_called()

    def test_failed_execute_never_drives_the_progress_display(
        self, make_task: JournalTaskFactory, mocker
    ):
        progress = MagicMock(spec=TaskProgress)
        deps = TaskDependencies(progress=progress)
        mocker.patch(f"{_MODULE}.get_journal_disk_usage", return_value=200 * _MIB)
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=True)
        mocker.patch(
            f"{_MODULE}.vacuum_journal",
            return_value=_result(returncode=1, stderr="failed", success=False),
        )
        task = make_task(deps=deps)

        result = task.execute()

        assert result.is_failed()
        progress.start.assert_not_called()
        progress.spinner.assert_not_called()
        progress.pause.assert_not_called()
        progress.advance.assert_not_called()


class TestPromptGuard:
    """
    Certify the sudo choreography with the shared fail-fast prompt guard.

    `execute()` pre-warms sudo with `sudo -v` first and then vacuums via
    `sudo journalctl ...`, without ever starting a progress display — so both guarded
    launches happen while the display is not live. The real helpers above the launch seam
    (`ensure_sudo_credentials`, `get_journal_disk_usage`, `vacuum_journal`) stay real: the
    ledger answers the unprivileged `journalctl --disk-usage` queries from canned stdout
    so the real parser computes the reported usage.
    """

    @pytest.fixture
    def prompt_guard(self, prompt_guard_ledger: PromptGuardLedger) -> PromptGuardLedger:
        ledger = prompt_guard_ledger
        ledger.canned_stdout[("journalctl", "--disk-usage")] = _GUARD_LOG_LINE
        return ledger

    @pytest.fixture
    def task_deps(self, prompt_guard: PromptGuardLedger) -> Iterator[TaskDependencies]:
        """
        Class-scoped override: tasks under the guard receive progress via TaskDependencies.

        Teardown stops the render (`run()`'s finally never runs for direct-execute tests)
        and re-asserts the ledger, because `post_execute()`/`rollback()` deliberately
        swallow `Exception` — a guard raise caught there would otherwise pass silently.
        """
        progress = bind_guard_progress(prompt_guard)
        yield TaskDependencies(progress=progress)
        progress.stop()
        assert not prompt_guard.violations, f"prompt-guard violations: {prompt_guard.violations}"

    @pytest.fixture
    def task(
        self, make_task: JournalTaskFactory, task_deps: TaskDependencies
    ) -> JournalCleanupTask:
        """Task with the guard-bound adapter and a threshold that lets the run proceed."""
        return make_task(
            deps=task_deps,
            vacuum_days=_GUARD_VACUUM_DAYS,
            rotate_first=True,
            min_usage_mb=0,
        )

    def test_task_drives_the_guard_bound_adapter(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger
    ):
        """The bundle must deliver the bound adapter itself — the guard reads `is_live` off it."""
        assert task.progress is prompt_guard.progress

    def test_execute_pre_warms_sudo_before_the_vacuum(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger
    ):
        """
        The `-v` refresh must be the first sudo call of the run — before the journalctl
        vacuum — so a declined prompt aborts before any destructive action.
        """
        result = task.execute()

        assert result.is_success()
        # Recorded argv is sudo-prefixed; compare tokens after the "sudo" entry.
        order = [argv[1] for argv, _ in prompt_guard.guarded_calls]
        assert order == ["-v", "journalctl"], f"unexpected order: {prompt_guard.guarded_calls}"

    def test_vacuum_is_the_only_journalctl_launch_after_the_refresh(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger
    ):
        """
        The refresh launches nothing journalctl-related, and exactly one sudo journalctl
        vacuum follows it — the unprivileged `--disk-usage` probes are not guarded launches.
        """
        result = task.execute()

        assert result.is_success()
        refresh_indices = [
            index for index, (argv, _) in enumerate(prompt_guard.guarded_calls) if argv[1] == "-v"
        ]
        assert len(refresh_indices) == 1, f"expected one refresh, got {prompt_guard.guarded_calls}"
        journalctl_calls = [
            (index, argv)
            for index, (argv, _) in enumerate(prompt_guard.guarded_calls)
            if argv[1] == "journalctl"
        ]
        assert len(journalctl_calls) == 1, (
            f"expected exactly one vacuum launch, got {prompt_guard.guarded_calls}"
        )
        vac_index, vac_argv = journalctl_calls[0]
        assert vac_index > refresh_indices[0]
        assert vac_argv == (
            "sudo",
            "journalctl",
            "--rotate",
            f"--vacuum-time={_GUARD_VACUUM_DAYS}d",
        )

    def test_vacuum_runs_with_display_not_live(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger
    ):
        """
        The vacuum must execute with the display not live even though the `-v` pre-warm
        would let the guard accept a live launch.
        """
        result = task.execute()

        assert result.is_success()
        vacuum_calls = [
            (argv, was_live)
            for argv, was_live in prompt_guard.guarded_calls
            if argv[1] == "journalctl"
        ]
        assert len(vacuum_calls) == 1
        _, was_live = vacuum_calls[0]
        assert was_live is False, "vacuum must run with the display not live"

    def test_ledger_records_both_guarded_launches(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger
    ):
        """Anti-vacuous control: the ledger must observe both real guarded helpers."""
        task.execute()

        assert len(prompt_guard.guarded_calls) == _GUARDED_LAUNCHES_PER_RUN
        assert prompt_guard.first_tokens() == {"-v", "journalctl"}

    def test_canned_stdout_powers_the_real_disk_usage_parser(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger
    ):
        """The real `get_journal_disk_usage` parses the seeded `--disk-usage` line."""
        result = task.execute()

        assert result.is_success()
        assert result.details == JournalCleanupDetails(
            vacuum_days=_GUARD_VACUUM_DAYS,
            rotated=True,
            usage_before_bytes=_GUARD_USAGE_BYTES,
            usage_after_bytes=_GUARD_USAGE_BYTES,
            bytes_freed=0,
        )
        # Only the two sudo launches are recorded; the unprivileged probes are not guarded.
        assert all(argv[1] != "--disk-usage" for argv, _ in prompt_guard.guarded_calls)

    def test_declined_prewarm_leaves_no_guarded_launches(
        self, task: JournalCleanupTask, prompt_guard: PromptGuardLedger, mocker
    ):
        """
        A declined `sudo -v` aborts before the vacuum — mirroring the mirrorlist-update
        guard, the decline is simulated by stubbing the module-level helper so nothing
        launches and `guarded_calls` stays empty.
        """
        mocker.patch(f"{_MODULE}.ensure_sudo_credentials", return_value=False)

        result = task.execute()

        assert result.is_failed()
        assert prompt_guard.guarded_calls == [], "no sudo traffic may follow a declined pre-warm"
        assert result.details == JournalCleanupDetails(
            vacuum_days=_GUARD_VACUUM_DAYS,
            rotated=False,
        )
