"""
Task implementations for Archcare.

Concrete maintenance task classes that inherit from [`BaseTask`][archcare.core.base_task.BaseTask]
and implement the system maintenance operations exposed through the CLI. Each task produces a typed
[`TaskResult`][archcare.core.models.TaskResult] with a per-task details payload from
[`archcare.core.task_details`][].

This package is the *tasks* layer of the architecture: it orchestrates the `utils/` OS-boundary
helpers according to the workflow defined in `core/`, without depending on `cli/` or `services/`.
Registration happens exclusively in the static task registry (`cli/context.py`
`DEFAULT_TASK_REGISTRY`), not here.

Available tasks:

- `failed-services`: Detects failed systemd services, filters out ignored ones, and collects
    diagnostic details (status, recent journal logs).
- `health-check`: Runs system health checks — disk, memory, CPU, filesystem errors, pacman database,
    and package file integrity — and reports findings by severity.
- `journal-cleanup`: Rotates and vacuums the systemd journal using configured retention days, with a
    minimum-usage threshold and reported disk space reclaimed.
- `mirrorlist-update`: Refreshes the pacman mirrorlist via `reflector` with automatic backup,
    validation, and rollback.
- `maintenance-check`: Scheduler-aware report of due/overdue tasks, failed automated tasks, and
    broken systemd timers, with notification and report-file support.
- `system-update`: Full `pacman -Syu` plus `paru -Sua` upgrade with pre-flight checks, pacman sync
    database rollback, pacnew and removed-package reporting, and package cache pruning.

Public API:
    - [`FailedServicesTask`][]: Failed systemd service detection and diagnostics
    - [`HealthCheckTask`][]: Comprehensive system health checks
    - [`JournalCleanupTask`][]: Systemd journal rotation and vacuuming with retention threshold
    - [`MirrorlistUpdateTask`][]: Reflector-based mirrorlist refresh with rollback
    - [`MaintenanceCheckTask`][]: Task schedule/overdue monitoring
    - [`SystemUpdateTask`][]: Full pacman + AUR system upgrade with rollback safety

See Also:
    - [`BaseTask`][archcare.core.base_task.BaseTask]: Abstract task contract and execution workflow
    - [`archcare.core.task_details`][]: Details dataclasses each task produces
"""

from .failed_services import FailedServicesTask
from .health_check import HealthCheckTask
from .journal_cleanup import JournalCleanupTask
from .maintenance_check import MaintenanceCheckTask
from .mirrorlist_update import MirrorlistUpdateTask
from .system_update import SystemUpdateTask

__all__ = [
    "FailedServicesTask",
    "HealthCheckTask",
    "JournalCleanupTask",
    "MaintenanceCheckTask",
    "MirrorlistUpdateTask",
    "SystemUpdateTask",
]
