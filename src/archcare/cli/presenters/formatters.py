"""
Task detail formatters.

Concrete implementations of the
[`TaskDetailFormatter`][archcare.core.formatter.TaskDetailFormatter] port, each rendering one task's
execution details as Rich-markup terminal output. Routing from task name to formatter class lives in
[`TaskRegistry`][archcare.core.task_registry.TaskRegistry], not here — this module only supplies the
CLI-specific rendering for each domain.

Each formatter returns a list of Rich-markup strings, which are appended to the task result panel by
[`TaskPresenter`][archcare.cli.presenters.task_presenter.TaskPresenter] in verbose mode.

Formatters provided:

- [`FailedServicesFormatter`][]: failed systemd units, with log excerpts
- [`HealthCheckFormatter`][]: health issues plus system resource summary
- [`JournalCleanupFormatter`][]: journal retention, rotation, and reclaimed disk space
- [`MirrorlistUpdateFormatter`][]: mirror count changes, backup path, previous update time
- [`MaintenanceCheckFormatter`][]: tasks needing attention plus schedule summary
- [`SystemUpdateFormatter`][]: upgrade counts, AUR build failures, removals, `.pacnew` files,
  rollback snapshot, and freed cache space

See Also:
    - [`archcare.core.formatter`][]: The port (protocol) these implement
    - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: Name → formatter routing
"""

from rich.markup import escape

from archcare.core import (
    FailedServiceInfo,
    FailedServicesDetails,
    HealthCheckDetails,
    HealthCheckSummary,
    IssueSeverity,
    JournalCleanupDetails,
    MaintenanceCheckDetails,
    MaintenanceCheckSummary,
    MirrorlistUpdateDetails,
    SystemUpdateDetails,
)
from archcare.utils import format_bytes


class FailedServicesFormatter:
    """
    Formats details for the `failed-services` task.

    Renders the failure counts (total, requiring attention, ignored) and — when any non-ignored
    failures exist — a detailed listing of each failed service with description, status, and the
    last few journal log lines.

    See also:
        - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: The place where the formatters
            get registered
        - [`render_run`][archcare.cli.presenters.task_presenter.TaskPresenter.render_run]: The
            method which uses this presenter
        - [`FailedServicesTask`][archcare.tasks.failed_services.FailedServicesTask]: The task that
            this formatter renders the details for
    """

    def format(self, details: FailedServicesDetails) -> list[str]:
        """
        Render `failed-services` task details as Rich-markup lines.

        Args:
            details (FailedServicesDetails): Counts and per-service failure info from the
                `failed-services` run.

        Returns:
            (list[str]): Rich-markup lines summarizing the failure counts and, when present, each
                failing service (with status and recent log excerpts, truncated to 160 chars,
                last 3 lines).
        """
        lines = []

        lines.append(f"[blue]  Total failed: {details.total_failed}[/blue]")
        lines.append(f"[red]   Requiring attention: {details.actual_failures}[/red]")
        lines.append(f"[dim]  Ignored: {details.ignored}[/dim]")

        if failures := details.failed_services:
            lines.append("\n[bold]Failed Services:[/bold]")

            self._add_failure_details(failures, lines)

        return lines

    @staticmethod
    def _add_failure_details(failed_services: list[FailedServiceInfo], lines: list[str]):
        """
        Append detailed failed services information to lines.

        For each failure: the unit name (red), its description (when present), its active state,
        and up to the last 3 journal log lines with each line truncated to 160 characters.

        Args:
            failed_services (list[FailedServiceInfo]): Failed units to detail, in list order.
            lines (list[str]): Accumulator list the markup lines are appended to.
        """
        for failure in failed_services:
            lines.append(f"  • [red]{failure.service}[/red]")
            if desc := failure.description:
                lines.append(f"    {desc}")
            lines.append(f"    Status: {failure.active}")

            # Show a few log lines
            if logs := failure.logs:
                lines.append("    Recent logs:")
                # Show last 3 logs and truncate each to 160 chars
                lines.extend(f"      {escape(log[:160])}" for log in logs[-3:])


class HealthCheckFormatter:
    """
    Formats details for the `health-check` task.

    Renders health issues and warnings as bulleted lists (red/yellow respectively), followed by a
    system summary: color-coded resource usage (disk/memory/CPU), filesystem error count, pacman
    database and installed package health, and system uptime.

    See also:
        - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: The place where the formatters
            get registered
        - [`render_run`][archcare.cli.presenters.task_presenter.TaskPresenter.render_run]: The
            method which uses this presenter
        - [`HealthCheckTask`][archcare.tasks.health_check.HealthCheckTask]: The task that this
            formatter renders the details for
    """

    def format(self, details: HealthCheckDetails) -> list[str]:
        """
        Render `health-check` task details as Rich-markup lines.

        Args:
            details (HealthCheckDetails): Issues/warnings lists plus the [`HealthCheckSummary`][]
                from the health-check run.

        Returns:
            (list[str]): Rich-markup lines with the critical issues section (when present), warnings
                section (when present), and the system summary.
        """
        lines = []

        if issues := details.issues:
            lines.append("\n[bold red]Critical Issues:[/bold red]")
            lines.extend(f"  • {issue}" for issue in issues)

        if warnings := details.warnings:
            lines.append("\n[bold yellow]Warnings:[/bold yellow]")
            lines.extend(f"  • {warning}" for warning in warnings)

        # Show summary statistics
        summary = details.summary
        self._format_summary(lines, summary)

        return lines

    @staticmethod
    def _format_summary(lines: list[str], summary: HealthCheckSummary):
        """
        Append the system health summary to lines.

        Resource usage percentages are color-coded by threshold: disk and memory turn yellow above
        80% and red above 90%; CPU turns yellow above 90%. Filesystem errors are shown in red when
        non-zero; the pacman database and installed package files are reported as `Healthy` (green)
        or `Issues Detected` (red).

        Args:
            lines (list[str]): Accumulator list the markup lines are appended to.
            summary (HealthCheckSummary): Aggregated health metrics to render.
        """
        lines.append("\n[bold]System Summary:[/bold]")

        # Format resource usage metrics
        for usage, pct, thresholds in [
            ("Disk Usage", summary.disk_usage_percent, [(90, "red"), (80, "yellow")]),
            (
                "Memory Usage",
                summary.memory_usage_percent,
                [(90, "red"), (80, "yellow")],
            ),
            ("CPU Usage", summary.cpu_usage_percent, [(90, "yellow")]),
        ]:
            color = next((color for threshold, color in thresholds if pct > threshold), "green")
            lines.append(f"  {usage}: [{color}]{pct:.1f}%[/{color}]")

        # Filesystem errors
        if summary.filesystem_errors_count > 0:
            lines.append(f"  Filesystem Errors: [red]{summary.filesystem_errors_count}[/red]")

        # Pacman and package status
        for label, healthy in [
            ("Pacman Database", summary.pacman_healthy),
            ("Installed Package Files", summary.packages_healthy),
        ]:
            status = "[green]Healthy[/green]" if healthy else "[red]Issues Detected[/red]"
            lines.append(f"  {label}: {status}")

        # Uptime
        lines.append(f"  System Uptime: {summary.uptime}")


class JournalCleanupFormatter:
    """
    Formats details for the `journal-cleanup` task.

    Renders the retention window, the rotation that let the vacuum reclaim the active journal file,
    and — when the usage was measurable — the journal size before and after the cleanup together
    with the space reclaimed. Unmeasurable usage is omitted rather than reported as a failure, since
    it reflects a reporting limitation of `journalctl --disk-usage`.

    See also:
        - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: The place where the formatters
            get registered
        - [`render_run`][archcare.cli.presenters.task_presenter.TaskPresenter.render_run]: The
            method which uses this presenter
        - [`JournalCleanupTask`][archcare.tasks.journal_cleanup.JournalCleanupTask]: The task that
            this formatter renders the details for
        - [`format_bytes`][archcare.utils.system.format_bytes]: Renders the raw byte counts as
            human-readable sizes
    """

    def format(self, details: JournalCleanupDetails) -> list[str]:
        """
        Render `journal-cleanup` task details as Rich-markup lines.

        Args:
            details (JournalCleanupDetails): Retention and rotation flags plus the before/after
                journal usage (and freed bytes) from the `journal-cleanup` run.

        Returns:
            (list[str]): Rich-markup lines: the retention window, the rotation line when the active
                journal was rotated, and the usage transition (with freed space) when both
                measurements are known — or just the before figure when only that one is. No usage
                line is emitted when both measurements are unavailable.
        """
        lines = [f"  Retention: {details.vacuum_days} days"]

        if details.rotated:
            lines.append("  Rotated active journal: yes")

        if (before := details.usage_before_bytes) is not None:
            if (after := details.usage_after_bytes) is not None:
                freed = (
                    details.bytes_freed
                    if details.bytes_freed is not None
                    else max(before - after, 0)
                )
                lines.append(
                    f"  Usage: {format_bytes(before)} -> {format_bytes(after)} "
                    f"({format_bytes(freed)} freed)"
                )
            else:
                lines.append(f"  Usage before: {format_bytes(before)}")

        return lines


class MirrorlistUpdateFormatter:
    """
    Formats details for the `mirrorlist-update` task.

    Renders the mirror count change (old → new), the backup file path, and the previous update
    timestamp. Fields absent from the run (e.g., no backup taken) are simply omitted from
    the output.

    See also:
        - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: The place where the formatters
            get registered
        - [`render_run`][archcare.cli.presenters.task_presenter.TaskPresenter.render_run]: The
            method which uses this presenter
        - [`MirrorlistUpdateTask`][archcare.tasks.mirrorlist_update.MirrorlistUpdateTask]: The task
            that this formatter renders the details for
    """

    def format(self, details: MirrorlistUpdateDetails) -> list[str]:
        """
        Render `mirrorlist-update` task details as Rich-markup lines.

        Args:
            details (MirrorlistUpdateDetails): Mirror counts, backup path, and previous file info
                from the mirrorlist-update run.

        Returns:
            (list[str]): Rich-markup lines, one per available datum: the mirror count transition,
                the backup location, and the previous update time. Empty when nothing changed.
        """
        lines = []

        if (old_mirrors := details.old_mirrors) is not None and (
            new_mirrors := details.new_mirrors
        ) is not None:
            lines.append(f"  Mirrors: {old_mirrors} → {new_mirrors}")

        if backup_path := details.backup_path:
            lines.append(f"  Backup: {backup_path}")

        if last_modified := details.old_info.last_modified:
            lines.append(f"  Previous update: {last_modified}")

        return lines


class MaintenanceCheckFormatter:
    """
    Formats details for the `maintenance-check` task.

    Renders the tasks needing attention (with severity badges: red `❗ CRITICAL` or yellow
    ` WARNING`) followed by a schedule summary (total monitored tasks and counts by severity).
    This is a compact textual alternative to the full report rendered by
    [`MaintenanceCheckPresenter`][archcare.cli.presenters.maintenance_presenter.MaintenanceCheckPresenter].

    See also:
        - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: The place where the formatters
            get registered
        - [`render_run`][archcare.cli.presenters.task_presenter.TaskPresenter.render_run]: The
            method which uses this presenter
        - [`MaintenanceCheckTask`][archcare.tasks.maintenance_check.MaintenanceCheckTask]: The task
            that this formatter renders the details for
    """

    def format(self, details: MaintenanceCheckDetails) -> list[str]:
        """
        Render `maintenance-check` details as Rich-markup lines.

        Args:
            details (MaintenanceCheckDetails): Tasks needing attention plus the
                [`MaintenanceCheckSummary`][] from the maintenance-check run.

        Returns:
            (list[str]): Rich-markup lines with the "Tasks needing attention" section (when present)
                and the summary counts.
        """
        lines = []

        if tasks_needing_attention := details.tasks_needing_attention:
            severity_mapping = {
                IssueSeverity.CRITICAL: "[red]❗ CRITICAL[/red]",
                IssueSeverity.WARNING: "[yellow] WARNING[/yellow]",
            }
            lines.append("[bold]Tasks needing attention: [/bold]")
            for issue in tasks_needing_attention:
                lines.append(f"[blue]  • {issue.task_name}[/blue]")
                lines.append(f"    ▶ {severity_mapping[issue.severity]}")

        # Show summary statistics
        summary = details.summary
        self._format_summary(lines, summary)

        return lines

    @staticmethod
    def _format_summary(lines: list[str], summary: MaintenanceCheckSummary):
        """
        Append the maintenance schedule summary to lines.

        Args:
            lines (list[str]): Accumulator list the markup lines are appended to.
            summary (MaintenanceCheckSummary): Aggregated schedule counts to render: total monitored
                tasks and critical/warning/info issue counts.
        """
        lines.extend(
            [
                "\n[bold]Summary: [/bold]",
                f"  Total tasks monitored: {summary.total_tasks_monitored}",
                f"  Critical issues: {summary.critical_count}",
                f"  Warning issues: {summary.warning_count}",
                f"  Informational issues: {summary.info_count}\n",
            ]
        )


class SystemUpdateFormatter:
    """
    Formats details for the `system-update` task.

    Renders the pending-update counts, then — and only then — the things that need the user's
    attention: AUR builds that failed (as a yellow warning, since the transaction itself
    succeeded), packages that were removed, `.pacnew` files awaiting manual review, the
    pre-update snapshot ID rendered as a ready-to-paste `snapper rollback` command, and the
    cache space reclaimed. Every section is omitted when its backing data is absent, so a
    no-op run adds nothing to the output panel.

    Note: Deliberate ommision of package names
        The full `packages_upgraded` / `aur_packages_upgraded` name lists are deliberately **not**
        rendered as they're already shown in `pacman` and `paru` output.

    See also:
        - [`TaskRegistry`][archcare.core.task_registry.TaskRegistry]: The place where the formatters
            get registered
        - [`render_run`][archcare.cli.presenters.task_presenter.TaskPresenter.render_run]: The
            method which uses this presenter
        - [`SystemUpdateTask`][archcare.tasks.system_update.SystemUpdateTask]: The task that
            this formatter renders the details for
    """

    def format(self, details: SystemUpdateDetails) -> list[str]:
        """
        Render `system-update` task details as Rich-markup lines.

        Args:
            details (SystemUpdateDetails): Upgrade counts plus the failure, removal, `.pacnew`,
                snapshot, and cache-cleanup data from the `system-update` run.

        Returns:
            (list[str]): Rich-markup lines: the pending-update counts (when non-zero), the AUR
                failure warning, the removed packages, the `.pacnew` files, the rollback command
                (when a snapshot exists), and the freed cache size. Empty when there is nothing
                to show.
        """
        lines = []

        if counts := self._format_counts(details):
            lines.append(counts)

        if aur_failures := details.aur_packages_failed:
            lines.append("\n[bold yellow]AUR build failures:[/bold yellow]")
            lines.extend(f"  • [yellow]{pkg}[/yellow]" for pkg in aur_failures)

        if removed := details.packages_removed:
            lines.append("\n[bold]Packages removed:[/bold]")
            lines.extend(f"  • {pkg}" for pkg in removed)

        if pacnew_files := details.pacnew_files:
            lines.append("\n[bold].pacnew files (review manually):[/bold]")
            lines.extend(f"  • {path}" for path in pacnew_files)

        if (snapshot_id := details.pre_update_snapshot_id) is not None:
            lines.append(
                f"\n[blue]  Pre-update snapshot: {snapshot_id}[/blue]\n"
                f"[dim]  Roll back with: snapper rollback {snapshot_id}[/dim]"
            )

        if (freed := details.cache_freed_bytes) is not None:
            lines.append(f"  Cache cleaned: {format_bytes(freed)} freed")

        return lines

    @staticmethod
    def _format_counts(details: SystemUpdateDetails) -> str:
        """
        Build the single `Packages:` counts line.

        Only the non-zero sides are named, so the line reads `3 repository, 1 AUR` or just
        `7 repository`. A fully up-to-date system yields no line at all.

        Args:
            details (SystemUpdateDetails): Details whose pending-update counts are rendered.

        Returns:
            str: The counts line, or an empty string when both counts are zero.
        """
        parts = []
        if repo := details.repo_updates_count:
            parts.append(f"{repo} repository")
        if aur := details.aur_updates_count:
            parts.append(f"{aur} AUR")

        return f"  Packages: {', '.join(parts)}" if parts else ""
