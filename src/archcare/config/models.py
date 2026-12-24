"""
Configuration models for Archcare using [Pydantic](https://pydantic.dev/)

This module defines the data contracts for Archcare's configuration system, which is built
around three main concepts:

1. **Task Configuration** ([`TaskConfig`][], [`TasksConfig`][]): Defined in `tasks.toml`, specifies
    which maintenance tasks to run, their frequency, execution type (automated vs manual), and
    enabled state.

2. **Application Settings** ([`AppSettings`][]): Defined in `settings.toml`, controls
    global behavior like logging, confirmations, and task-specific options (e.g.,
    `mirrorlist-update`, `maintenance-check`, etc.).

3. **Runtime State** ([`TaskState`][], [`AppState`][]): Persisted in `state.json`, tracks task
    execution history (last run, next due, run count, errors) to enable scheduling decisions.

All models use Pydantic's validation framework to ensure type safety and provide clear error
messages on configuration errors.
"""

from datetime import datetime
from os import getenv
from pathlib import Path
from pwd import getpwnam
from typing import Self

from pydantic import (
    BaseModel,
    Field,
    computed_field,
    field_serializer,
    field_validator,
    model_validator,
)

from archcare.utils import is_valid_systemd_unit_name

from .enums import LogLevel, SkipReason, TaskStatus, TaskType
from .exceptions import (
    HomeDirectoryResolutionError,
    InvalidTaskTypeFilterError,
    InvalidUnitNameError,
    UnknownTaskError,
)


class TaskConfig(BaseModel):
    """
    Configuration for a single maintenance task

    Defines how a task should behave: its name, execution type (automated vs manual),
    frequency, description, and enabled state. Aggregated by [`TasksConfig`][].

    Attributes:
        name (str): Unique identifier for the task (alphanumeric, hyphens, underscores)
              Used as dict key and in CLI commands; must be globally unique

              Examples: "health-check", "mirrorlist-update", "failed_services"

        task_type (TaskType): Controls execution mode (see TaskType enum)

            - `"automated"`: runs on schedule without user interaction
            - `"manual"`: only runs on explicit user command

        frequency (int): How often task should run, in days (must be > 0).
                   Defines `next_due` calculation: `last_run` + frequency days

        description (str): Human-readable purpose, shown in CLI output and logs
                    Example: "Check for due system maintenance tasks"

        enabled (bool): Whether task should execute; disabled tasks are skipped with
                        reason `DISABLED`. Useful for temporary configuration without deletion.

    Example Configuration:
        ```toml title="tasks.toml"
        [health-check]
        type = "automated"
        frequency = 7
        description = "Perform health checks on system components"
        enabled = true

        [mirrorlist-update]
        type = "manual"
        frequency = 15
        description = "Update pacman mirror list for optimal download speeds"
        enabled = true

        [maintenance-check]
        type = "automated"
        frequency = 30
        description = "Check for due system maintenance tasks"
        enabled = true
        ```

    Validation:
        - name must be alphanumeric (with hyphens/underscores only)
        - frequency must be > 0 (raises `ValueError` otherwise)
        - `task_type` serialized to string for TOML compatibility

    State Interaction:
        Paired with `TaskState` (same name key in `AppState.tasks`) to track
        execution history. A `TaskConfig` defines the policy; `TaskState` tracks
        actual runs (`last_run`, `last_status`, `next_due`).

    See also:
        - [`TasksConfig`][]: collection of all task configurations
        - [`AppState`][]: runtime state including task execution history
        - [`TaskState`][]: per-task execution state (last run, next due, last status)
    """

    name: str = Field(..., description="Unique task identifier")
    task_type: TaskType = Field(
        ...,
        alias="type",
        description="Whether task runs automatically or requires manual trigger",
    )
    frequency: int = Field(..., gt=0, description="Number of days between task executions")
    description: str = Field(..., description="Human-readable task description")
    enabled: bool = Field(default=True, description="Whether task is enabled")

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """
        Ensure task name is valid.

        Args:
            v (str): The task name to validate.

        Returns:
            str: The validated task name.

        Raises:
            ValueError: If the task name contains invalid characters.

        Examples:
            >>> from archcare.config.models import TaskConfig
            >>> TaskConfig.validate_name("health-check")
            'health-check'
            >>> TaskConfig.validate_name("health_check")
            'health_check'
            >>> TaskConfig.validate_name("health.check")
            Traceback (most recent call last):
            ...
            ValueError: Task name must be alphanumeric with hyphens/underscores: health.check
        """
        if not v.replace("-", "").replace("_", "").isalnum():
            raise ValueError(f"Task name must be alphanumeric with hyphens/underscores: {v}")
        return v

    @field_serializer("task_type")
    def serialize_task_type(self, task_type: TaskType) -> str:
        """
        Serialize task_type to string for TOML compatibility.

        Args:
            task_type (TaskType): The `TaskType` enum value to serialize.

        Returns:
            str: The string representation of the task type.

        Examples:
            >>> from archcare.config.models import TaskConfig
            >>> config = TaskConfig(
            ...     name="test", type=TaskType.AUTOMATED, frequency=7, description="test"
            ... )
            >>> config.serialize_task_type(TaskType.AUTOMATED)
            'automated'
            >>> config.serialize_task_type(TaskType.MANUAL)
            'manual'
        """
        return str(task_type)


class TasksConfig(BaseModel):
    """
    Collection of all task configurations

    Loaded from `tasks.toml` and serves as the task registry for the application.
    Provides query methods to filter tasks by type or enabled state, enabling
    orchestration logic (e.g., "run all enabled automated tasks").

    Attributes:
        tasks (dict[str, TaskConfig]): Dict mapping task names (str) to `TaskConfig` objects.
               Empty dict if no tasks defined (fallback for graceful failure)

    Methods:
        get_enabled_tasks: Get only enabled tasks.
        get_tasks_by_type: Get tasks filtered by type.
        get_task: Get a specific task by name.

    Examples:
        >>> from archcare.config.models import TasksConfig
        >>> tasks_config = TasksConfig(
        ...     tasks={
        ...         "health-check": TaskConfig(
        ...             name="health-check",
        ...             type=TaskType.AUTOMATED,
        ...             frequency=7,
        ...             description="...",
        ...             enabled=True,
        ...         ),
        ...         "mirrorlist-update": TaskConfig(
        ...             name="mirrorlist-update",
        ...             type=TaskType.MANUAL,
        ...             frequency=15,
        ...             description="...",
        ...             enabled=True,
        ...         ),
        ...     }
        ... )
        >>> print(tasks_config.tasks["health-check"].name)
        health-check
        >>> print(tasks_config.tasks["mirrorlist-update"].frequency)
        15
    """

    tasks: dict[str, TaskConfig] = Field(
        default_factory=dict, description="Map of task name to task configuration"
    )

    def get_enabled_tasks(self) -> dict[str, TaskConfig]:
        """
        Get only enabled tasks

        Return only tasks with `enabled=True`, filtered from all configured tasks.

        Returns:
            (dict[str, TaskConfig]): Mapping of task names to their configurations

        Examples:
            >>> from archcare.config.models import TasksConfig
            >>> tasks_config = TasksConfig(
            ...     tasks={
            ...         "health-check": TaskConfig(
            ...             name="health-check",
            ...             type=TaskType.AUTOMATED,
            ...             frequency=7,
            ...             description="...",
            ...             enabled=True,
            ...         ),
            ...         "mirrorlist-update": TaskConfig(
            ...             name="mirrorlist-update",
            ...             type=TaskType.MANUAL,
            ...             frequency=15,
            ...             description="...",
            ...             enabled=False,
            ...         ),
            ...     }
            ... )
            >>> enabled_tasks = tasks_config.get_enabled_tasks()
            >>> print(tuple(enabled_tasks.keys()))
            ('health-check',)
        """
        return {name: task for name, task in self.tasks.items() if task.enabled}

    def get_tasks_by_type(self, task_type: str) -> dict[str, TaskConfig]:
        """
        Get tasks filtered by type

        Returns tasks matching type and enabled=True.

        Args:
            task_type (str): "automated" or "manual" (case-sensitive)

        Returns:
            (dict[str, TaskConfig]): Mapping of task names to their configurations

        Raises:
            InvalidTaskTypeFilterError: If task_type is not 'automated' or 'manual'.

        Examples:
            >>> from archcare.config.models import TasksConfig
            >>> config = TasksConfig(
            ...     tasks={
            ...         "health-check": TaskConfig(
            ...             name="health-check",
            ...             type=TaskType.AUTOMATED,
            ...             frequency=7,
            ...             description="...",
            ...             enabled=True,
            ...         ),
            ...         "mirrorlist-update": TaskConfig(
            ...             name="mirrorlist-update",
            ...             type=TaskType.MANUAL,
            ...             frequency=15,
            ...             description="...",
            ...             enabled=True,
            ...         ),
            ...     }
            ... )
            >>> auto = config.get_tasks_by_type("automated")
            >>> print(tuple(auto.keys()))
            ('health-check',)
            >>> manual = config.get_tasks_by_type("manual")
            >>> print(tuple(manual.keys()))
            ('mirrorlist-update',)
        """
        if task_type not in ["automated", "manual"]:
            raise InvalidTaskTypeFilterError(task_type)
        return {
            name: task
            for name, task in self.tasks.items()
            if str(task.task_type) == task_type and task.enabled
        }

    def get_task(self, name: str) -> TaskConfig:
        """
        Get a specific task by name

        Returns a single task by name, even if disabled.

        Args:
            name (str): Exact task name (must exist)

        Returns:
            TaskConfig: The configuration for the requested task

        Raises:
            UnknownTaskError: If the task does not exist.

        Examples:
            >>> from archcare.config.models import TasksConfig
            >>> config = TasksConfig(
            ...     tasks={
            ...         "health-check": TaskConfig(
            ...             name="health-check",
            ...             type=TaskType.AUTOMATED,
            ...             frequency=7,
            ...             description="...",
            ...             enabled=True,
            ...         ),
            ...         "mirrorlist-update": TaskConfig(
            ...             name="mirrorlist-update",
            ...             type=TaskType.MANUAL,
            ...             frequency=15,
            ...             description="...",
            ...             enabled=True,
            ...         ),
            ...     }
            ... )
            >>> task_cfg = config.get_task("health-check")
            >>> print(task_cfg.frequency)
            7
        """
        task_name = self.tasks.get(name)
        if not task_name:
            raise UnknownTaskError(name)
        return task_name


class IgnoredServicesConfig(BaseModel):
    """
    Configuration for services to ignore in `failed-services` task

    Part of tasks configuration; allows users to exclude specific systemd services from the
    `failed-services` task. Useful for services that are expected to fail or restart frequently and
    don't need monitoring.

    Attributes:
        services (list[str]): List of systemd service names to ignore during the check. Empty list
            means no services are ignored (all are monitored)

    Validation:
        - Each service name must be a valid systemd unit name (alphanumeric, dots, hyphens)
        - Invalid names raise InvalidUnitNameError with list of offending names
        - Names are case-sensitive; "nginx" != "Nginx"

    Example Configuration:
        ```toml title="ignored-services.toml"
        services = [
            "custom-watchdog.service",  # Custom app that's expected to fail
        ]
        ```

    Methods:
        is_ignored: Check if a service should be ignored.

    Edge Cases:
        - Service listed but not installed: No effect (validation passes)
        - Typo in service name: Task will never find it; recommend validation on save
    """

    services: list[str] = Field(
        default_factory=list, description="List of systemd service names to ignore"
    )

    @field_validator("services")
    @classmethod
    def validate_service_names(cls, v: list[str]) -> list[str]:
        """
        Validate service names against systemd unit naming conventions.

        Args:
            v (list[str]): List of service names to validate.

        Returns:
            list[str]: The validated list of service names.

        Raises:
            InvalidUnitNameError: If any service name is invalid.

        Examples:
            >>> from archcare.config.models import IgnoredServicesConfig
            >>> IgnoredServicesConfig.validate_service_names(
            ...     ["nginx.service", "custom-watchdog.service"]
            ... )
            ['nginx.service', 'custom-watchdog.service']
            >>> IgnoredServicesConfig.validate_service_names(
            ...     ["invalid service"]  # doctest: +NORMALIZE_WHITESPACE
            ... )
            Traceback (most recent call last):
            ...
            archcare.config.exceptions.InvalidUnitNameError:
                Invalid systemd unit name(s) in ignored-services config:
                ['invalid service']
        """
        invalid = [name for name in v if not is_valid_systemd_unit_name(name)]
        if invalid:
            raise InvalidUnitNameError(invalid)
        return v

    def is_ignored(self, service_name: str) -> bool:
        """
        Check if a service should be ignored

        Checks whether the systemd service should be ignored in the check.

        Args:
            service_name (str): Systemd unit name

        Returns:
            bool: True if service is in ignore list, False otherwise

        Examples:
            >>> ignored_cfg = IgnoredServicesConfig(services=["watchdog.service"])
            >>> if not ignored_cfg.is_ignored("nginx.service"):
            ...     print(f"Failed service: nginx")  # Printed
            Failed service: nginx
            >>> if not ignored_cfg.is_ignored("watchdog.service"):
            ...     print(f"Failed service: watchdog")  # Not printed if ignored
        """
        return service_name in self.services


# TODO: refactor all of the setting models to a dedicated file
class MirrorlistSettings(BaseModel):
    """
    Settings for `mirrorlist-update` task

    Configures how the `mirrorlist-update` task downloads and ranks Arch Linux package mirrors. Uses
    [Reflector](https://wiki.archlinux.org/title/Reflector) behind the scenes to fetch and rank
    mirrors based on country, protocol, and sync recency.

    Attributes:
        path (pathlib.Path): Path to write the updated mirrorlist file. Defaults to
            `/etc/pacman.d/mirrorlist`.

        country (str | list[str]): Country/countries for mirror selection (single string or list).
            Supports ISO 3166 country codes (e.g., "DE" for Germany). Defaults to "Germany".
            ```sh
            # Available countries
            reflector --list-countries
            ```

        protocol (str): Transfer protocol for mirrors. Defaults to "https".

            - "http": Use HTTP protocol (unencrypted, unsafe)
            - "https": Use HTTPS protocol (encrypted, recommended)
            - "rsync": Use Rsync protocol (needs proper configuration as it may be disabled)

        sort: Ranking criterion for returned mirrors. Must be one of "age", "rate", "country",
            "score", "delay". Defaults to "rate" (download speed).
            See [Reflector docs](https://xyne.dev/projects/reflector/) for details on
            each sort option.

        latest: Number of most recently synced mirrors to consider (Range: 1-50 | Default: 20).

        number_of_mirrors: Final count of mirrors to include in `/etc/pacman.d/mirrorlist`
            (Range: 1-50 | Default: 5)

            Typical: 5-15 mirrors balances redundancy and performance

        backup_retention_count: Number of old mirrorlist backup files to retain
            during cleanup in `post_execute()`. (Range: >= 1 | Default: 5)

            Higher values keep more history; lower values save disk space.

    Example Configurations:
        ```toml title="settings.toml"
        # Conservative: 3 fast, recent German mirrors
        [mirrorlist]
        country = "Germany"
        protocol = "https"
        sort = "rate"
        latest = 15
        number_of_mirrors = 3

        # Balanced: 5 mirrors from 3 countries, ranked by score
        [mirrorlist]
        country = ["Germany", "Netherlands", "France"]
        protocol = "https"
        sort = "score"
        latest = 20
        number_of_mirrors = 5

        # Redundant: 15 mirrors, prefer recent syncs
        [mirrorlist]
        country = "Germany"
        protocol = "https"
        sort = "age"
        latest = 30
        number_of_mirrors = 15
        ```

    Validation:
        - protocol must be one of: "http", "https", "rsync"
        - sort must be one of: "age", "rate", "country", "score", "delay"
        - latest and number_of_mirrors are integers in [1, 50]

    Integration:
        - `mirrorlist-update` task uses these settings to construct reflector command
        - Output written to path (requires sudo on typical systems)
        - Logs reflect country, sort, latest for audit trail

    Troubleshooting:
        - "No mirrors found": Relax latest or sort criteria
        - "Too slow": Reduce number_of_mirrors or prefer "score" sort. See
            [mirror status page](https://archlinux.org/mirrors/status/) for details
            on how it's calculated.
    """

    path: Path = Field(
        default=Path("/etc/pacman.d/mirrorlist"),
        description="Path to store the mirrorlists",
    )
    country: str | list[str] = Field(default="Germany", description="Country for mirror selection")
    protocol: str = Field(default="https", description="Protocol to use (http/https/rsync)")
    sort: str = Field(default="rate", description="The criteria to sort the mirrors with")
    latest: int = Field(
        default=20,
        ge=1,
        le=50,
        description="The number of most recently synchronized mirrors",
    )
    number_of_mirrors: int = Field(
        default=5, ge=1, le=50, description="Number of mirrors to include"
    )
    backup_retention_count: int = Field(
        default=5,
        ge=1,
        description="Number of old mirrorlist backups to retain during cleanup",
    )

    @field_validator("protocol")
    @classmethod
    def validate_protocol(cls, v: str) -> str:
        """
        Validate protocol value.

        Args:
            v (str): The protocol string to validate.

        Returns:
            str: The validated protocol string.

        Raises:
            ValueError: If protocol is not one of "http", "https", or "rsync".

        Examples:
            >>> from archcare.config.models import MirrorlistSettings
            >>> MirrorlistSettings.validate_protocol("https")
            'https'
            >>> MirrorlistSettings.validate_protocol("ftp")
            Traceback (most recent call last):
            ...
            ValueError: protocol must be 'http', 'https', or 'rsync'
        """
        if v not in ["http", "https", "rsync"]:
            raise ValueError("protocol must be 'http', 'https', or 'rsync'")
        return v

    @field_validator("sort")
    @classmethod
    def validate_sort(cls, v: str) -> str:
        """
        Validate sort value.

        Args:
            v (str): The sort string to validate.

        Returns:
            str: The validated sort string.

        Raises:
            ValueError: If sort is not one of the valid sort options.

        Examples:
            >>> from archcare.config.models import MirrorlistSettings
            >>> MirrorlistSettings.validate_sort("rate")
            'rate'
            >>> MirrorlistSettings.validate_sort("invalid")
            Traceback (most recent call last):
            ...
            ValueError: sort must be one of ['age', 'rate', 'country', 'score', 'delay']
        """
        valid_sorts = ["age", "rate", "country", "score", "delay"]
        if v not in valid_sorts:
            raise ValueError(f"sort must be one of {valid_sorts}")
        return v

    @field_serializer("path")
    def serialize_path(self, v: Path) -> str:
        """
        Serialize the mirrorlist path to a string for TOML compatibility.

        Args:
            v (pathlib.Path): The Path object to serialize.

        Returns:
            str: The string representation of the path.

        Examples:
            >>> from pathlib import Path
            >>> from archcare.config.models import MirrorlistSettings
            >>> settings = MirrorlistSettings()
            >>> settings.serialize_path(Path("/etc/pacman.d/mirrorlist"))
            '/etc/pacman.d/mirrorlist'
        """
        return str(v)


class HealthCheckSettings(BaseModel):
    """
    Settings for `health-check` task thresholds.

    Configures severity thresholds for each system health metric. All percentages
    are integers 0-100. Warning thresholds must be strictly less than critical
    thresholds for the same resource (enforced by cross-field validators).

    Attributes:
        cpu_warning_percent (int): CPU usage percentage above which a warning
            is emitted. (Default: 90)
        memory_critical_percent (int): Memory usage percentage above which a
            critical issue is recorded. (Default: 90)
        memory_warning_percent (int): Memory usage percentage above which a
            warning is emitted (below critical). (Default: 80)
        swap_warning_percent (int): Swap usage percentage above which a
            warning is emitted. (Default: 50)
        disk_critical_percent (int): Disk usage percentage above which a
            critical issue is recorded. (Default: 90)
        disk_warning_percent (int): Disk usage percentage above which a
            warning is emitted (below critical). (Default: 80)

    Example Configurations:
        ```toml title="settings.toml"
        # Strict thresholds
        [health_check]
        cpu_warning_percent = 85
        memory_critical_percent = 85
        memory_warning_percent = 75
        swap_warning_percent = 40
        disk_critical_percent = 85
        disk_warning_percent = 75

        # Relaxed thresholds
        [health_check]
        cpu_warning_percent = 95
        memory_critical_percent = 95
        memory_warning_percent = 85
        swap_warning_percent = 60
        disk_critical_percent = 95
        disk_warning_percent = 85
        ```

    Validation:
        - All percentages must be in range 0-100
        - `memory_warning_percent` < `memory_critical_percent`
        - `disk_warning_percent` < `disk_critical_percent`

    Integration:
        - `health-check` task reads these via `self.settings.health_check`
        - Thresholds appear in task docstring table (kept in sync by convention)
    """

    cpu_warning_percent: int = Field(
        default=90, ge=0, le=100, description="CPU usage % for warning"
    )
    memory_critical_percent: int = Field(
        default=90, ge=0, le=100, description="Memory usage % for critical issue"
    )
    memory_warning_percent: int = Field(
        default=80, ge=0, le=100, description="Memory usage % for warning"
    )
    swap_warning_percent: int = Field(
        default=50, ge=0, le=100, description="Swap usage % for warning"
    )
    disk_critical_percent: int = Field(
        default=90, ge=0, le=100, description="Disk usage % for critical issue"
    )
    disk_warning_percent: int = Field(
        default=80, ge=0, le=100, description="Disk usage % for warning"
    )

    @model_validator(mode="after")
    def validate_threshold_ordering(self) -> Self:
        if self.memory_warning_percent >= self.memory_critical_percent:
            raise ValueError("memory_warning_percent must be < memory_critical_percent")
        if self.disk_warning_percent >= self.disk_critical_percent:
            raise ValueError("disk_warning_percent must be < disk_critical_percent")
        return self


class MaintenanceCheckSettings(BaseModel):
    """
    Settings for `maintenance-check` task

    Configures the `maintenance-check` task, including the threshold days for `WARNING`
    and `CRITICAL` alerts, output mode, and report retention.

    Attributes:
        critical_threshold_days (int): Days overdue before task flagged as CRITICAL. (Default: 7)

        warning_threshold_days (int): Days overdue before task flagged as WARNING. (Default: 0)

        output_mode (str): Where to write maintenance check report. (Default: "terminal")

              - "terminal": Print to console
              - "file": Write to `~/.local/state/archcare/reports/maintenance-check-*.txt`
              - "both": Both terminal and file

        show_notifications (bool): Send desktop notifications for overdue tasks. (Default: True)

        notification_level (str): Minimum severity to trigger notifications. (Defualt: "warning")

            - "critical": Only notify if critical (doesn't notify on warnings)
            - "warning": Notify if warning or critical
            - "info": Notify on any finding (verbose)

        report_retention_days (int): Number of days to keep the report files. (Default: 30)

        require_acknowledgment (bool): Require user to acknowledge critical issues
            before proceeding. (Default: True)

    Example Configurations:
        ```toml title="settings.toml"
        # Strict monitoring: Warn at 1 day, critical at 7 days
        [maintenance_check]
        critical_threshold_days = 7
        warning_threshold_days = 1
        output_mode = "both"
        show_notifications = true
        notification_level = "warning"

        # Relaxed: Only care about critical overages
        [maintenance_check]
        critical_threshold_days = 14
        warning_threshold_days = 0
        output_mode = "terminal"
        show_notifications = true
        notification_level = "critical"

        # Silent mode: Log only, no notifications
        [maintenance_check]
        critical_threshold_days = 7
        warning_threshold_days = 0
        output_mode = "file"
        show_notifications = false
        require_acknowledgment = false
        ```

    Validation:
        - `output_mode` must be one of: "terminal", "file", "both"
        - `notification_level` must be one of: "critical", "warning", "info"
        - `critical_threshold_days` >= 0
        - `report_retention_days` >= 1 (at least 1 day)
        - `warning_threshold_days` must be strictly less than `critical_threshold_days`
          (enforced by a cross-field model validator)

    State Tracking:
        - Reports saved to `~/.local/state/archcare/reports/maintenance-check-YYYY-MM-DD.txt`
        - Old reports automatically deleted per `report_retention_days`
        - Each report includes task name, last run, next due, days overdue, and severity
    """

    critical_threshold_days: int = Field(
        default=7, ge=0, description="Days overdue before task is considered critical"
    )
    warning_threshold_days: int = Field(
        default=0, ge=0, description="Days overdue before task is considered warning"
    )
    output_mode: str = Field(
        default="terminal", description="Output mode: 'terminal', 'file', or 'both'"
    )
    show_notifications: bool = Field(default=True, description="Show desktop notifications")
    notification_level: str = Field(
        default="warning",
        description="Minimum severity for notifications: 'critical', 'warning', 'info'",
    )
    report_retention_days: int = Field(
        default=30, ge=1, description="Days to keep maintenance check reports"
    )
    require_acknowledgment: bool = Field(
        default=True, description="Require user acknowledgment for critical issues"
    )

    @field_validator("output_mode")
    @classmethod
    def validate_output_mode(cls, v: str) -> str:
        """
        Validate output mode value.

        Args:
            v (str): The output mode string to validate.

        Returns:
            str: The validated output mode string.

        Raises:
            ValueError: If `output_mode` is not one of "terminal", "file", or "both".

        Examples:
            >>> from archcare.config.models import MaintenanceCheckSettings
            >>> MaintenanceCheckSettings.validate_output_mode("terminal")
            'terminal'
            >>> MaintenanceCheckSettings.validate_output_mode("invalid")
            Traceback (most recent call last):
            ...
            ValueError: output_mode must be one of: terminal, file, both
        """
        valid_modes = ["terminal", "file", "both"]
        if v not in valid_modes:
            raise ValueError(f"output_mode must be one of: {', '.join(valid_modes)}")
        return v

    @field_validator("notification_level")
    @classmethod
    def validate_notification_level(cls, v: str) -> str:
        """
        Validate notification level value.

        Args:
            v (str): The notification level string to validate.

        Returns:
            str: The validated notification level string.

        Raises:
            ValueError: If notification_level is not one of "critical", "warning", or "info".

        Examples:
            >>> from archcare.config.models import MaintenanceCheckSettings
            >>> MaintenanceCheckSettings.validate_notification_level("warning")
            'warning'
            >>> MaintenanceCheckSettings.validate_notification_level("invalid")
            Traceback (most recent call last):
            ...
            ValueError: notification_level must be one of: critical, warning, info
        """
        valid_levels = ["critical", "warning", "info"]
        if v not in valid_levels:
            raise ValueError(f"notification_level must be one of: {', '.join(valid_levels)}")
        return v

    @model_validator(mode="after")
    def validate_thresholds(self) -> Self:
        """
        Ensure the warning threshold is strictly below the critical threshold.

        Cross-field validation: `Field(lt=...)` cannot reference a sibling field,
        so the comparison is done here after both fields have passed their own
        field-level validation.

        Returns:
            Self: The validated model instance.

        Raises:
            ValueError: If `warning_threshold_days` is greater than or equal to
                `critical_threshold_days`.
        """
        if self.warning_threshold_days >= self.critical_threshold_days:
            raise ValueError(
                f"warning_threshold_days ({self.warning_threshold_days}) must be less than "
                f"critical_threshold_days ({self.critical_threshold_days})"
            )
        return self


class SystemUpdateSettings(BaseModel):
    """
    Settings for `system-update` task.

    Controls the full pacman + AUR system upgrade performed by the `system-update` task:
    when the task counts as having work to do, and how aggressively the pacman package
    cache is pruned afterwards.

    Attributes:
        min_repo_updates_threshold (int): Minimum number of pending *official repository*
            updates required before the task does anything. (Range: >= 0 | Default: 30)

            Serves as the `should_run()` gate. With the default of `30` the task runs as
            soon as at least 30 packages are pending an update in the official repos. This is
            a whole-task gate — a repo count below the threshold also skips the AUR upgrade step.

        mirrorlist_stale_threshold_days (int): Mirrorlist age (in days) beyond which
            the task skips and suggests running `mirrorlist-update` first.
            (Range: >= 0 | Default: 7)

            Serves as the first gate in `should_run()`, checked before the repo update
            threshold. With the default of `7` the task skips if the mirrorlist is older
            than 7 days.

        cache_keep_versions (int): Number of cached versions to keep per *installed*
            package (including the current installed version), passed to `paccache` as `-rk<n>`.
            (Range: >= 0 | Default: 2)

            `paccache`'s own default is 3. Setting it to `0` purges every cached version
            of installed packages, which also removes the ability to downgrade a package
            with `pacman -U` after a bad update.

        cache_keep_uninstalled_versions (int): Number of cached versions to keep per
            *uninstalled* package, passed to `paccache` as `-ruk<n>`.
            (Range: >= 0 | Default: 1)

            Defaults to `1` because a package removed by an upgrade is uninstalled, and
            `archcare task recover system-update` can only reinstall it from the cache.
            Purging to `0` would delete the artifact that recovery path depends on, so one
            version is retained.

        news_acknowledge_cooldown_minutes (int): Minutes between repeated news
            acknowledgement prompts for unread Arch news, enforced once the user has been
            prompted at least once (Range: >= 0 | Default: 30). A value of `0` disables the
            cooldown and asks on every run.

    Example Configurations:
        ```toml title="settings.toml"
        # Default: only update once 30 repo packages are pending, keep 2 versions (current and
        # previous version); sensible default
        [system_update]
        min_repo_updates_threshold = 30
        mirrorlist_stale_threshold_days = 7
        cache_keep_versions = 2
        cache_keep_uninstalled_versions = 1
        news_acknowledge_cooldown_minutes = 30

        # Batched: only update once 200 repo packages are pending, deep downgrade cache
        [system_update]
        min_repo_updates_threshold = 200
        mirrorlist_stale_threshold_days = 7
        cache_keep_versions = 5
        cache_keep_uninstalled_versions = 1
        news_acknowledge_cooldown_minutes = 30

        # Aggressive: any single update is enough, trim the cache hard
        [system_update]
        min_repo_updates_threshold = 1
        mirrorlist_stale_threshold_days = 7
        cache_keep_versions = 1
        cache_keep_uninstalled_versions = 1
        news_acknowledge_cooldown_minutes = 30
        ```

    Validation:
        - `min_repo_updates_threshold` must be >= 0
        - `cache_keep_versions` must be >= 0
        - `cache_keep_uninstalled_versions` must be >= 0

    Integration:
        - `system-update` task reads these via `self.settings.system_update`
        - Both cache fields map directly onto a single
          `paccache -rk<cache_keep_versions> -ruk<cache_keep_uninstalled_versions>` call
          in `post_execute()`

    See also:
        - [`MirrorlistSettings`][]: Mirrorlist-specific settings
        - [`HealthCheckSettings`][]: Health check threshold settings
        - [`SystemUpdateDetails`][archcare.core.task_details.SystemUpdateDetails]: Details
            payload produced by the task these settings configure
    """

    min_repo_updates_threshold: int = Field(
        default=30,
        ge=0,
        description="Minimum pending repository updates before the task runs",
    )
    cache_keep_versions: int = Field(
        default=2,
        ge=0,
        description="Cached versions to keep per installed package",
    )
    cache_keep_uninstalled_versions: int = Field(
        default=1,
        ge=0,
        description="Cached versions to keep per uninstalled package",
    )
    news_acknowledge_cooldown_minutes: int = Field(
        default=30,
        ge=0,
        description="Minutes between repeated news acknowledgement prompts for unread Arch news",
    )
    mirrorlist_stale_threshold_days: int = Field(
        default=7,
        ge=0,
        description="Days after which mirrorlist is considered stale",
    )


class JournalCleanupSettings(BaseModel):
    """
    Settings for `journal-cleanup` task.

    Controls the systemd journal vacuum performed by the `journal-cleanup` task: how much history
    is kept, whether the active journal file is rotated first, and the disk usage below which
    the task decides there is nothing worth reclaiming.

    Attributes:
        vacuum_days (int): Remove journal entries older than this many days, passed to `journalctl`
            as `--vacuum-time=<vacuum_days>d`. (Range: >= 1 | Default: 7)

            The lower bound is `1` rather than `0` because `--vacuum-time=0d` purges the
            whole journal, including the current boot's entries. With the default of `7` one week of
            history survives, which is enough to investigate a recent failure.

        rotate_first (bool): Rotate active journal files before vacuuming, adding `--rotate` ahead
            of the vacuum switch. (Default: `True`)

            Rotation closes the journal file currently being written so the vacuum can reclaim it
            as well. Without it the active file survives the vacuum, and the space actually freed
            is smaller than the total reported by `journalctl --disk-usage`.

        min_usage_mb (int): Skip the task when the journal uses less than this many MiB.
            (Range: >= 0 | Default: 100)

            Serves as the `should_run()` gate, measured with `journalctl --disk-usage`.
            A value of `0` disables the gate: the task then vacuums on every run as long as
            the journal is persistent.

    Example Configurations:
        ```toml title="settings.toml"
        # Default: keep one week of history, rotate first, skip below 100 MiB
        [journal_cleanup]
        vacuum_days = 7
        rotate_first = true
        min_usage_mb = 100

        # Aggressive: keep only a single day, still rotate first, act on any usage
        [journal_cleanup]
        vacuum_days = 1
        rotate_first = true
        min_usage_mb = 0

        # Conservative: keep a month of history and leave small journals alone
        [journal_cleanup]
        vacuum_days = 30
        rotate_first = false
        min_usage_mb = 500
        ```

    Validation:
        - `vacuum_days` must be >= 1
        - `min_usage_mb` must be >= 0

    Integration:
        - `journal-cleanup` task reads these via `self.settings.journal_cleanup`
        - `vacuum_days` and `rotate_first` map directly onto a single
          `journalctl [--rotate] --vacuum-time=<vacuum_days>d` call
        - `min_usage_mb` is compared against `journalctl --disk-usage` in `should_run()`

    See also:
        - [`SystemUpdateSettings`][]: System update-specific settings
        - [`HealthCheckSettings`][]: Health check threshold settings
        - [`MaintenanceCheckSettings`][]: Maintenance check-specific settings
    """

    vacuum_days: int = Field(
        default=7,
        ge=1,
        description="Remove journal entries older than this many days",
    )
    rotate_first: bool = Field(
        default=True,
        description="Rotate active journal files before vacuuming",
    )
    min_usage_mb: int = Field(
        default=100,
        ge=0,
        description="Skip when the journal uses less than this many MiB (0 disables the gate)",
    )


class AppSettings(BaseModel):
    """
    Application-wide settings

    Master configuration loaded from `settings.toml`. Combines global settings
    (logging, user, behavior) with task-specific settings. Provides computed paths
    for state, logs, config, and reports directories.

    Attributes:
        user (str): The username. Set by [`UserContext`][] and used to resolve
            the home directory at runtime.

        log_retention_days (int): Age threshold for log file cleanup. (Default: 30)

        log_level (LogLevel): Logging verbosity.

        dry_run (bool): Simulate operations without making changes

        mirrorlist (MirrorlistSettings): Mirrorlist settings
        maintenance_check (MaintenanceCheckSettings): Maintenance check settings
        health_check (HealthCheckSettings): Health check threshold settings
        system_update (SystemUpdateSettings): System update settings
        journal_cleanup (JournalCleanupSettings): Journal cleanup settings

    Methods:
        home_dir: *(property)* User's home directory

        log_dir: *(property)* Log directory

        state_file: *(property)* State file path

        config_dir: *(property)* Config directory

        report_dir: *(property)* Report file directory

        ensure_directories: Create necessary directories if missing.
            Called during app initialization; idempotent (safe to call multiple times).

        recovery_dir: *(property)* Recovery record directory

    Example Configuration:
        ```toml title="settings.toml"
        log_retention_days = 30        # Keep 1 month of logs
        log_level = "INFO"             # Standard verbosity
        dry_run = false                # Actually run tasks

        [mirrorlist]
        country = "Germany"
        number_of_mirrors = 5

        [maintenance_check]
        critical_threshold_days = 7
        warning_threshold_days = 1
        show_notifications = true

        [health_check]
        cpu_warning_percent = 90
        memory_critical_percent = 90
        memory_warning_percent = 80
        swap_warning_percent = 50
        disk_critical_percent = 90
        disk_warning_percent = 80

        [journal_cleanup]
        vacuum_days = 7
        rotate_first = true
        min_usage_mb = 100
        ```

    Validation:
        - `home_dir` resolution requires user to exist (`pwd.getpwnam` check)
        - All computed paths must be absolute (enforced by [validate_paths][validate_paths])
        - Paths validated for syntax (resolvable) without requiring existence
        - [HomeDirectoryResolutionError][archcare.config.exceptions.HomeDirectoryResolutionError]
            raised if user lookup fails

    Examples:
        >>> settings = AppSettings()  # Create default settings
        >>> print(settings.log_level)
        INFO
        >>> print(settings.mirrorlist.protocol)
        https

    See also:
        - [`MirrorlistSettings`][]: Mirrorlist-specific settings
        - [`MaintenanceCheckSettings`][]: Maintenance check-specific settings
        - [`HealthCheckSettings`][]: Health check threshold settings
        - [`SystemUpdateSettings`][]: System update-specific settings
    """

    # Global settings
    # This corresponds to the global section in the settings.toml file

    # Username
    user: str | None = None

    # Logging
    log_retention_days: int = Field(
        default=30, ge=1, description="Number of days to keep log files"
    )
    log_level: LogLevel = Field(default=LogLevel.INFO, description="Logging level")

    # Behavior
    dry_run: bool = Field(default=False, description="Simulate operations without making changes")

    # mirrorlist-specific settings
    # This corresponds to the [mirrorlist] section in the settings.toml file
    mirrorlist: MirrorlistSettings = Field(
        default_factory=MirrorlistSettings,
        description="Settings for mirrorlist update task",
    )

    # maintenance check specific settings
    # This corresponds to the [maintenance_check] section in the settings.toml file
    maintenance_check: MaintenanceCheckSettings = Field(
        default_factory=MaintenanceCheckSettings,
        description="Settings for maintenance check task",
    )

    # health check specific settings
    # This corresponds to the [health_check] section in the settings.toml file
    health_check: HealthCheckSettings = Field(
        default_factory=HealthCheckSettings,
        description="Settings for health check task thresholds",
    )

    # system update specific settings
    # This corresponds to the [system_update] section in the settings.toml file
    system_update: SystemUpdateSettings = Field(
        default_factory=SystemUpdateSettings,
        description="Settings for system update task",
    )

    # journal cleanup specific settings
    # This corresponds to the [journal_cleanup] section in the settings.toml file
    journal_cleanup: JournalCleanupSettings = Field(
        default_factory=JournalCleanupSettings,
        description="Journal cleanup settings",
    )

    # Paths
    @computed_field
    @property
    def home_dir(self) -> Path:
        """
        Home directory of the user

        Uses `pwd.getpwnam` for robust resolution instead of hardcoded `/home/` paths.

        Resolution priority:
            1. `SUDO_USER`'s home (if running via sudo)
            2. `self.user`'s home (if `ARCHCARE_USER` or explicitly set)
            3. Current user's home (interactive fallback)
        """
        sudo_user = getenv("SUDO_USER")
        if sudo_user:
            return self._resolve_user_home(sudo_user)

        if self.user:
            return self._resolve_user_home(self.user)

        return Path.home()

    @staticmethod
    def _resolve_user_home(username: str) -> Path:
        """
        Resolve a user's home directory using pwd, with fallback

        Args:
            username: The username to look up.

        Returns:
            Path to the user's home directory.

        Raises:
            HomeDirectoryResolutionError: If the user does not exist or home cannot be resolved.

        Examples:
            >>> from archcare.config.models import AppSettings
            >>> import os
            >>> # This will succeed for existing users, but it's not deterministic for a doctest
            >>> # So only the returned object type will be tested
            >>> isinstance(AppSettings._resolve_user_home("root"), Path)
            True
        """
        try:
            return Path(getpwnam(username).pw_dir)
        except KeyError:
            # Fallback: try common path for systems where pwd might not work
            fallback = Path(f"/home/{username}")
            if fallback.exists():
                return fallback
            raise HomeDirectoryResolutionError(username) from KeyError(username)

    @computed_field
    @property
    def log_dir(self) -> Path:
        """
        Directory for log files

        Location: `~/.local/state/archcare/logs`

        Created by [`ensure_directories`][] if missing. Contains task-specific
        and Archcare master log files. Old logs cleaned up based on `log_retention_days` setting.

        Example:
            ```ansi
            ~/.local/state/archcare/logs/
            ├── archcare.log
            └── tasks
                ├── failed-services.log
                ├── health-check.log
                ├── maintenance-check.log
                └── mirrorlist-update.log
            ```
        """
        return self.home_dir / ".local/state/archcare/logs"

    @computed_field
    @property
    def state_file(self) -> Path:
        """
        File to track task execution state

        Location: `~/.local/state/archcare/state.json`

        Persists [`AppState`][] for app state management. Created by
        [`ConfigLoader`][archcare.config.loader.ConfigLoader] and updated after each task execution.
        Enables scheduling decisions.

        Example content:
            ```json title="state.json"
            {
                "tasks": {
                    "health-check": {
                        "last_run": "2025-08-17T10:30:00",
                        "last_status": "success",
                        "next_due": "2025-08-24T10:30:00",
                        "run_count": 52
                    }
                },
                "last_updated": "2025-08-17T10:30:00"
            }
            ```
        """
        return self.home_dir / ".local/state/archcare/state.json"

    @computed_field
    @property
    def config_dir(self) -> Path:
        """
        Configuration directory

        Location: `~/.config/archcare`

        Created by [`ensure_directories`][] if missing. Default config files are created with
        [`create_default_config_files`][archcare.config.loader.create_default_config_files].

        Example:
            ```ansi
            ~/.config/archcare/
            ├── tasks.toml      (task definitions)
            └── settings.toml   (application settings)
            ```
        """
        return self.home_dir / ".config/archcare"

    @computed_field
    @property
    def report_dir(self) -> Path:
        """
        Directory for maintenance check reports

        Location: `~/.local/state/archcare/reports`

        Created by [`ensure_directories`][] if missing. Stores `maintenance-check` task timestamped
        reports. Old reports auto-cleaned per `report_retention_days`.

        Example:
            ```ansi
            ~/.local/state/archcare/reports/
            ├── maintenance-check_20260715_010211.txt
            ├── maintenance-check_20260717_010914.txt
            └── maintenance-check_20260718_163151.txt
            ```
        """
        return self.home_dir / ".local/state/archcare/reports"

    @computed_field
    @property
    def recovery_dir(self) -> Path:
        """
        Directory for task-owned recovery records.

        Location: `~/.local/state/archcare/recovery`

        Created on demand by the tasks that write into it — deliberately *not* part of
        [`ensure_directories`][], so a user who never runs a recovery-producing task never
        gets an empty directory. Callers must `mkdir(parents=True, exist_ok=True)` before
        writing.

        Currently holds one file per task that produces recovery artifacts, e.g.
        `system-update.json` written by
        [`SystemUpdateTask.execute`][archcare.tasks.system_update.SystemUpdateTask.execute].

        Example:
            ```ansi
            ~/.local/state/archcare/recovery/
            ├── system-update.json
            └── manifests/
                ├── before_2026-09-28_140000.txt
                └── after_2026-09-28_140312.txt
            ```

        See also:
            - [`state_file`][]: Sibling record; the app-wide task history
        """
        return self.state_file.parent / "recovery"

    @model_validator(mode="after")
    def validate_paths(self) -> Self:
        """
        Validate that all computed paths are absolute and well-formed

        Checks:
            - Paths are absolute (not relative)
            - Paths are syntactically valid (resolvable without requiring existence)

        Does NOT create directories; [`ensure_directories`][] handles that.

        Raises:
            ValueError: If any path is relative or malformed

        Examples:
            >>> from archcare.config.models import AppSettings
            >>> settings = AppSettings(user="root")
            >>> settings.validate_paths()  # Should not raise
            AppSettings(user='root', ...)
        """
        paths = [
            self.log_dir,
            self.state_file,
            self.config_dir,
            self.report_dir,
        ]

        for path in paths:
            if not path.is_absolute():
                raise ValueError(f"Path must be absolute: {path}")

            # resolve(strict=False) validates path syntax and resolves ., .., ~
            # without requiring the path to actually exist on disk
            try:
                path.resolve(strict=False)
            except (OSError, RuntimeError) as e:
                raise ValueError(f"Malformed path {path}: {e}") from e

        return self

    @field_serializer("log_level")
    def serialize_log_level(self, log_level: LogLevel) -> str:
        """
        Serialize log level as a string.

        Args:
            log_level (LogLevel): The `LogLevel` enum value to serialize.

        Returns:
            str: The string representation of the log level.

        Examples:
            >>> from archcare.config.models import AppSettings
            >>> settings = AppSettings()
            >>> settings.serialize_log_level(LogLevel.DEBUG)
            'DEBUG'
            >>> settings.serialize_log_level(LogLevel.ERROR)
            'ERROR'
        """
        return str(log_level)

    def ensure_directories(self) -> None:
        """
        Create necessary directories if they don't exist

        Called during app initialization to set up the directory structure.

        Idempotent: safe to call multiple times.

        Creates:
            - `log_dir`: For storing log files
            - `state_file.parent`: For storing `state.json`
            - `config_dir`: For `tasks.toml` and `settings.toml`
            - `report_dir`: For `maintenance-check` task reports

        Raises:
            OSError: If mkdir fails (e.g., permission denied on parent dir)
        """
        paths = [
            self.log_dir,
            self.state_file.parent,
            self.config_dir,
            self.report_dir,
        ]
        for path in paths:
            path.mkdir(parents=True, exist_ok=True)


class TaskState(BaseModel):
    """
    Runtime state for a task

    Tracks the execution history of a single task. One `TaskState` exists per task (same key as
    [`TaskConfig`][] in the registry) and is persisted in `state.json`. Aggregated
    by [`AppState`][].

    Attributes:
        last_run (datetime.datetime | None): Timestamp of most recent execution attempt
            (success or failure) or `None` if task never ran.

        last_status (TaskStatus | None): Outcome of most recent execution or `None` if never run.

        next_due (datetime.datetime | None): Timestamp when task should run next or
            `None` if never calculated (task never run or disabled). First runs blocked by a
            skip or failure record `now()` so the task stays due for the next scheduler tick.

            Calculated as: `last_run` + frequency days (from [`TaskConfig`][])

        run_count (int): Total number of times task has been executed. Incremented by
            [`TaskExecutor`][archcare.core.executor.TaskExecutor] after each run.

        last_error (str | None): Error message from most recent failed run or
            `None` if `last_status` is not `FAILURE`.

        skip_reason (SkipReason | None): Reason task was skipped
            (if `last_status` is `SKIPPED`) or `None` if `last_status`
            is not `SKIPPED`.

        last_news_prompt (datetime.datetime | None): Timestamp of most recent news prompt
            or `None` if never prompted.

    JSON Persistence:
        Stored in `~/.local/state/archcare/state.json` as part of [`AppState`][].
        Serialized with datetime objects converted to ISO 8601 strings.
        Deserialized on app startup to restore history.

    Examples:
        >>> from datetime import datetime
        >>> from archcare.config.models import TaskState, TaskStatus, SkipReason
        >>> state = TaskState(
        ...     last_run=datetime(2025, 8, 17, 10, 30, 0),
        ...     last_status=TaskStatus.SUCCESS,
        ...     next_due=datetime(2025, 8, 24, 10, 30, 0),
        ...     run_count=52,
        ...     last_error=None,
        ...     skip_reason=None,
        ... )
        >>> print(state.run_count)
        52
        >>> print(state.last_status)
        success
    """

    last_run: datetime | None = Field(None, description="Timestamp of last execution")
    last_status: TaskStatus | None = Field(None, description="Status of last execution")
    next_due: datetime | None = Field(None, description="When task should run next")
    run_count: int = Field(
        default=0, ge=0, description="Total number of times task has been executed"
    )
    last_error: str | None = Field(None, description="Error message from last failed run")
    skip_reason: SkipReason | None = Field(None, description="Reason why task was skipped")
    last_news_prompt: datetime | None = Field(
        None,
        description="Timestamp of the most recent news acknowledgement prompt (system-update only)",
    )


class AppState(BaseModel):
    """
    Application state tracking task execution history

    Master state object persisted in `~/.local/state/archcare/state.json`. Combines [`TaskState`][]
    for all registered tasks; reconstructed on app startup from the JSON file. Updated by
    [`TaskExecutor`][archcare.core.executor.TaskExecutor] after each task run.

    Attributes:
        tasks (dict[str, TaskState]): Dict mapping task names (str) to `TaskState` objects. One
            entry per registered task (from [`TaskConfig`][]). `TaskState` created lazily on first
            access via [`get_task_state`][].

        last_updated: Timestamp of last state modification Auto-updated by [`update_task_state`][].

    Methods:
        get_task_state: Get state for a task, creating if it doesn't exist.
        set_task_news_prompt: Set the last news prompt timestamp.
        update_task_state: Update state after task execution.

    JSON Persistence Format:
        ```json
        {
            "tasks": {
                "health-check": {
                    "last_run": "2025-08-17T10:00:00",
                    "last_status": "success",
                    "next_due": "2025-08-24T10:00:00",
                    "run_count": 3,
                    "last_error": null,
                    "skip_reason": null
                },
                "mirrorlist-update": {
                    "last_run": null,
                    "last_status": null,
                    "next_due": null,
                    "run_count": 0,
                    "last_error": null,
                    "skip_reason": null
                }
            },
            "last_updated": "2025-08-17T10:30:00"
        }
        ```
    """

    tasks: dict[str, TaskState] = Field(
        default_factory=dict, description="Map of task name to task state"
    )
    last_updated: datetime = Field(
        default_factory=datetime.now, description="Last time state was updated"
    )

    def get_task_state(self, task_name: str) -> TaskState:
        """
        Get state for a task, creating if it doesn't exist

        Args:
            task_name (str): Name of the task (must match [`TaskConfig`][] key)

        Returns:
            Corresponding `TaskState` object, lazily created if it doesn't exist

        Examples:
            >>> from archcare.config.models import AppState, TaskState
            >>> app_state = AppState()
            >>> state = app_state.get_task_state("health-check")
            >>> isinstance(state, TaskState)
            True
            >>> # Second call returns the same object
            >>> app_state.get_task_state("health-check") is state
            True
        """
        if task_name not in self.tasks:
            self.tasks[task_name] = TaskState()
        return self.tasks[task_name]

    def set_task_news_prompt(self, task_name: str, timestamp: datetime | None = None) -> None:
        """
        Record the timestamp at which the news acknowledgement prompt was last shown for a task.

        Args:
            task_name (str): Name of the task (must match `TaskConfig` key, e.g. "system-update").
            timestamp (datetime.datetime | None): When the prompt was shown; defaults to now.
        """
        state = self.get_task_state(task_name)
        state.last_news_prompt = timestamp or datetime.now()

    def update_task_state(
        self,
        task_name: str,
        status: TaskStatus,
        next_due: datetime | None = None,
        error: str | None = None,
        skip_reason: SkipReason | None = None,
    ) -> None:
        """
        Update state after task execution

        Args:
            task_name (str): Name of the task (must match TaskConfig key)
            status (TaskStatus): Outcome of task execution
            next_due (datetime.datetime | None): When to run next
            error (str | None): Error message if `FAILURE` (optional)
            skip_reason (SkipReason | None): Why skipped if `SKIPPED` (optional)

        Note:
            `last_run` and `run_count` are updated on *every* outcome (including skips),
            while `next_due` advancement is conditional per `_calculate_next_due()`.

        Examples:
            >>> from datetime import datetime
            >>> from archcare.config.models import AppState, TaskStatus
            >>> app_state = AppState()
            >>> next_due = datetime(2025, 8, 24, 10, 30, 0)
            >>> app_state.update_task_state("health-check", TaskStatus.SUCCESS, next_due=next_due)
            >>> state = app_state.tasks["health-check"]
            >>> state.run_count
            1
            >>> str(state.last_status)
            'success'
            >>> state.next_due == next_due
            True
        """
        state = self.get_task_state(task_name)
        state.last_run = datetime.now()
        state.last_status = status
        state.next_due = next_due
        state.run_count += 1
        state.last_error = error
        state.skip_reason = skip_reason
        self.last_updated = datetime.now()
