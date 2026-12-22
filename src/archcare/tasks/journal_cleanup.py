"""
Journal cleanup task implementation for Archcare.

This module provides `JournalCleanupTask`, a maintenance task that rotates and vacuums the systemd
journal so old log entries do not accumulate on disk. It is registered in the static task registry
and exposed to users as the `journal-cleanup` command.

Workflow:
    1. `pre_check()` verifies that `journalctl` is installed.
    2. `should_run()` skips when the journal is volatile (no persistent `/var/log/journal`
        directory), measures the current journal disk usage and caches it for `execute()`, and
        skips when that usage is below the configured `min_usage_mb` threshold (unless the threshold
        is `0` or the usage cannot be read).
    3. `execute()` pre-warms sudo credentials with `sudo -v` as the very first step, measures
        the journal usage if `should_run()` did not already cache it, runs
        [`vacuum_journal`][] with the parameters from
        [`JournalCleanupSettings`][archcare.config.models.JournalCleanupSettings]
        (`vacuum_days`, `rotate_first`), measures usage again, and records the outcome
        in a [`JournalCleanupDetails`][] payload.
    4. `post_execute()` uses the base no-op implementation.

!!! note "Privilege and prompting"
    The vacuum is a sudo-bound operation, so `execute()` calls `ensure_sudo_credentials()` first —
    the sudo prompt (if the timestamp is stale) happens before any destructive action and before
    any progress display exists. The task never starts a progress bar, spinner, or pause bracket.

!!! warning "Irreversible deletion"
    Vacuuming permanently deletes journal entries older than `vacuum_days`. There is no rollback:
    deleted journal data cannot be restored, so `rollback()` is an explicit documented no-op.

See Also:
    - [`BaseTask`][]: Abstract workflow this task implements
    - [`TaskResult`][]: The structured result object that the task returns
    - [`JournalCleanupDetails`][]: Details schema produced by this task
    - [`archcare.utils.journal`][]: Journal usage measurement and vacuum helpers
    - [`JournalCleanupSettings`][archcare.config.models.JournalCleanupSettings]: Retention,
        rotation, and threshold configuration
"""

from loguru import logger

from archcare.config import AppSettings, AppState, SkipReason, TaskConfig
from archcare.core import (
    BaseTask,
    JournalCleanupDetails,
    TaskDependencies,
    TaskResult,
    failed,
    success,
)
from archcare.utils import (
    check_command_exists,
    ensure_sudo_credentials,
    get_journal_disk_usage,
    is_journal_persistent,
    vacuum_journal,
)

_BYTES_PER_MIB = 1024 * 1024


class JournalCleanupTask(BaseTask):
    """
    Rotate and vacuum old systemd journal entries with a disk-usage gate.

    The task measures the journal's disk usage, skips when it is below the configured threshold,
    and otherwise runs `journalctl [--rotate] --vacuum-time=<vacuum_days>d` via sudo, reporting
    before/after usage and bytes reclaimed.

    This task follows the [`BaseTask`][] Template Method contract:

    - `pre_check()`: requires `journalctl` in `PATH`
    - `should_run()`: skip on volatile storage, measure and cache usage, skip below threshold
    - `execute()`: pre-warm sudo → measure usage → vacuum → measure usage → report
    - `post_execute()`: inherited no-op
    - `rollback()`: explicit no-op, because journal deletion is irreversible
    """

    # Journal disk usage in bytes measured by `should_run()`, reused by `execute()` so the journal
    # is not queried twice. A class-level `None` default keeps
    # direct `execute()` calls working (which then measure usage themselves).
    _usage_before: int | None = None

    def __init__(
        self,
        config: TaskConfig,
        settings: AppSettings,
        *,
        state: AppState | None = None,
        deps: TaskDependencies | None = None,
    ) -> None:
        """
        Initialize the journal cleanup task.

        Args:
            config (TaskConfig): Task-specific configuration (e.g., enabled, frequency).
            settings (AppSettings): Application-wide settings (e.g., log levels, paths).

        Keyword Args:
            state (AppState | None): Shared execution state for the task run.
            deps (TaskDependencies | None): Optional behavioral collaborators (interaction,
                progress, notification manager).

        Examples:
            >>> from archcare.config import AppSettings, TaskConfig
            >>> from archcare.tasks.journal_cleanup import JournalCleanupTask
            >>> config = TaskConfig.model_validate(
            ...     {
            ...         "name": "journal-cleanup",
            ...         "type": "automated",
            ...         "frequency": 30,
            ...         "description": "Clean old systemd journal logs",
            ...     }
            ... )
            >>> task = JournalCleanupTask(config, AppSettings(user=None))
            >>> task.name
            'journal-cleanup'
            >>> task.rollback() is None
            True
        """
        super().__init__(config, settings, state=state, deps=deps)
        self._journal_settings = self.settings.journal_cleanup

    def pre_check(self) -> tuple[bool, str]:
        """
        Verify prerequisites for the journal cleanup.

        Checks that `journalctl` is available in `PATH`.

        Returns:
            (tuple[bool, str]): A tuple of:

                - `can_run` (`bool`): `True` if `journalctl` is available, `False` otherwise.
                - `reason` (`str`): Explanation when `journalctl` is missing (empty string on
                    success).
        """
        if not check_command_exists("journalctl"):
            return False, "journalctl command not found"

        return True, ""

    def should_run(self) -> tuple[bool, str, SkipReason | None]:
        """
        Decide whether the journal should be vacuumed.

        Applies the gates in order:

        1. Volatile storage (no persistent journal directory) skips with `NO_WORK_NEEDED`,
            because vacuuming volatile storage would only delete the current boot's logs.
        2. `min_usage_mb == 0` disables the usage gate, so the task runs regardless.
        3. When the usage is known and below `min_usage_mb` (compared in MiB), skip with
            `NO_WORK_NEEDED`. Unreadable usage fails open and runs.

        Returns:
            (tuple[bool, str, SkipReason | None]): A tuple of:

                - `should_run` (`bool`): `True` if the cleanup should proceed, `False` otherwise.
                - `reason` (`str`): Explanatory reason when skipping (empty if running).
                - `skip_reason` (`SkipReason | None`): `SkipReason.NO_WORK_NEEDED` when skipped,
                    `None` otherwise.

        Side Effects:
            Queries the journal disk usage via [`get_journal_disk_usage`][] and stores the result
            in `self._usage_before` (including `None` when unreadable).
        """
        # Gate 1: Check if journal storage is persistent. If not, skip.
        if not is_journal_persistent():
            logger.info("Journal storage is volatile; skipping cleanup")
            return (
                False,
                "Journal storage is volatile; nothing to vacuum",
                SkipReason.NO_WORK_NEEDED,
            )

        self._usage_before = get_journal_disk_usage()
        min_usage_mb = self._journal_settings.min_usage_mb

        # Gate 2: Short-circuit path; check whether it's disabled in the settings
        if min_usage_mb == 0:
            return True, "", None

        # Gate 3: Check whether the current usage is below the threshold
        # NOTE: `self._usage_before` is `None` when the journal disk usage is unreadable.
        threshold_bytes = min_usage_mb * _BYTES_PER_MIB
        if self._usage_before is not None and self._usage_before < threshold_bytes:
            logger.info(
                f"Journal usage ({self._usage_before} bytes) is below the "
                f"{min_usage_mb} MiB threshold; skipping cleanup"
            )
            return (
                False,
                f"Journal usage is below the {min_usage_mb} MiB threshold",
                SkipReason.NO_WORK_NEEDED,
            )

        return True, "", None

    def execute(self) -> TaskResult[JournalCleanupDetails]:
        """
        Rotate and vacuum old systemd journal entries.

        Process:
            1. Pre-warm sudo credentials with `sudo -v` as the very first operation. A declined
                prompt returns a `FAILURE` result without launching the vacuum. No progress display
                is ever started, so the prompt reaches the terminal cleanly.
            2. Reuse `self._usage_before` from `should_run()` when set; otherwise measure the
                current journal usage now.
            3. Run `vacuum_journal()` with `vacuum_days` and `rotate_first` from
                [`JournalCleanupSettings`][archcare.config.models.JournalCleanupSettings].
            4. On a non-zero result, return a `FAILURE` result carrying the stderr text and the
                partial details.
            5. Measure the journal usage again, compute `bytes_freed` clamped at `0` when both
                measurements are known (otherwise `None`), and return a `SUCCESS` result.

        Returns:
            (TaskResult[JournalCleanupDetails]):
                Result whose `details` is a `JournalCleanupDetails`:

                - `success` with before/after usage and clamped `bytes_freed`.
                - `failed` if sudo credentials were declined (nothing was launched, so `rotated`
                    is `False`) or `journalctl` failed.

        Side Effects:
            - Deletes journal entries older than `vacuum_days` via sudo (irreversible).
            - Emits Loguru log messages at `info`/`debug`/`error` levels.
        """
        logger.info("Starting journal cleanup")

        # Pre-warm sudo credentials first: the vacuum is sudo-bound and a declined prompt must
        # abort before any destructive action. No display is rendered, so the prompt is clean.
        if not ensure_sudo_credentials():
            logger.error("Could not obtain sudo credentials; refusing to vacuum the journal")
            return failed(
                "Could not obtain sudo credentials: the sudo prompt failed or was declined."
                " Refusing to vacuum the systemd journal.",
                error="sudo credentials declined",
                details=JournalCleanupDetails(
                    vacuum_days=self._journal_settings.vacuum_days,
                    rotated=False,
                    usage_before_bytes=self._usage_before,
                ),
            )

        usage_before = self._usage_before
        if usage_before is None:
            logger.debug("Measuring journal disk usage before cleanup")
            usage_before = get_journal_disk_usage()
            self._usage_before = usage_before

        logger.info(
            f"Vacuuming journal entries older than {self._journal_settings.vacuum_days} days"
            + (" after rotating active files" if self._journal_settings.rotate_first else "")
        )
        result = vacuum_journal(
            self._journal_settings.vacuum_days, rotate=self._journal_settings.rotate_first
        )

        if not result.success:
            logger.error(f"Journal vacuum failed: {result.stderr}")
            return failed(
                "Journal cleanup failed: "
                f"{result.stderr or f'journalctl exited with code {result.returncode}'}",
                error=result.stderr,
                details=JournalCleanupDetails(
                    vacuum_days=self._journal_settings.vacuum_days,
                    rotated=self._journal_settings.rotate_first,
                    usage_before_bytes=usage_before,
                ),
            )

        logger.debug("Measuring journal disk usage after cleanup")
        usage_after = get_journal_disk_usage()

        bytes_freed: int | None = None
        if usage_before is not None and usage_after is not None:
            bytes_freed = max(usage_before - usage_after, 0)

        logger.info(
            f"Journal cleanup completed: before={usage_before} bytes, "
            f"after={usage_after} bytes, freed={bytes_freed} bytes"
        )

        return success(
            "Journal cleanup completed successfully",
            details=JournalCleanupDetails(
                vacuum_days=self._journal_settings.vacuum_days,
                rotated=self._journal_settings.rotate_first,
                usage_before_bytes=usage_before,
                usage_after_bytes=usage_after,
                bytes_freed=bytes_freed,
            ),
        )

    def rollback(self) -> None:
        """
        No-op rollback hook: journal deletion is irreversible.

        Vacuuming permanently deletes journal entries older than `vacuum_days`, so there is no
        backup to restore. This explicit override documents that limitation rather than relying
        on the inherited no-op.
        """
        return
