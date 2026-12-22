"""Unit tests for TaskExecutor."""

from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest

from archcare.config import (
    AppSettings,
    AppState,
    ConfigLoader,
    SkipReason,
    TaskConfig,
    TasksConfig,
    TaskStatus,
    UserContext,
)
from archcare.core import (
    BaseTask,
    TaskDependencies,
    TaskDescriptor,
    TaskRegistry,
    TaskResult,
    TaskScheduler,
    failed,
    skipped,
    success,
)
from archcare.core.executor import TaskExecutor
from archcare.core.notifications import NotificationManager
from archcare.core.progress import NoOpProgress, TaskProgress

_MODULE = "archcare.core.executor"

pytestmark = pytest.mark.usefixtures("no_task_logging")

# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class RecordingInteraction:
    """
    Stub + spy implementation of the TaskInteraction port.

    confirm_response controls the return value of every confirm() call.
    notifications and confirmations record every call for assertion.
    """

    def __init__(self, confirm_response: bool = False) -> None:
        self.notifications: list[tuple[str, str]] = []
        self.confirmations: list[str] = []
        self._confirm_response = confirm_response

    def notify(self, message: str, level: str = "info") -> None:
        self.notifications.append((message, level))

    def confirm(self, prompt: str) -> bool:
        self.confirmations.append(prompt)
        return self._confirm_response


class FakeTask(BaseTask):
    """Minimal BaseTask that always succeeds — used to verify a task ran."""

    def execute(self) -> TaskResult:
        return success("FakeTask completed")


class NoWorkTask(BaseTask):
    """BaseTask whose should_run() always reports there is nothing to do."""

    def should_run(self) -> tuple[bool, str, SkipReason | None]:
        return False, "Nothing to do", SkipReason.NO_WORK_NEEDED

    def execute(self) -> TaskResult:  # never reached
        return success("unreachable")


class DependencyFailedTask(BaseTask):
    """BaseTask whose pre_check fails — produces a DEPENDENCY_FAILED skip."""

    def pre_check(self) -> tuple[bool, str]:
        return False, "missing dependency"

    def execute(self) -> TaskResult:  # never reached
        return success("unreachable")


class FailingTask(BaseTask):
    """BaseTask whose execute returns a graceful failure result."""

    def execute(self) -> TaskResult:
        return failed("FailingTask failed", error="boom")


# ---------------------------------------------------------------------------
# Fixtures and Helpers
# ---------------------------------------------------------------------------

_EMPTY_REGISTRY = TaskRegistry(())  # for tests that don't care which tasks exist


@pytest.fixture
def tasks_config_with_disabled(
    automated_task: TaskConfig, disabled_task: TaskConfig
) -> TasksConfig:
    """Config containing both an enabled and a disabled task."""
    return TasksConfig(
        tasks={
            automated_task.name: automated_task,
            disabled_task.name: disabled_task,
        }
    )


@pytest.fixture
def mock_manager_class(mocker) -> MagicMock:
    return mocker.patch(f"{_MODULE}.NotificationManager")


def _make_executor(
    tasks_config: TasksConfig,
    state: AppState,
    interaction: RecordingInteraction,
    user: str | None = None,
    notification_manager: MagicMock | None = None,
    user_context: MagicMock | None = None,
    progress: MagicMock | None = None,
    task_class: type[BaseTask] = FakeTask,
) -> TaskExecutor:
    """
    Build a real TaskExecutor backed by a mock ConfigLoader.

    FakeTask is registered for every task present in tasks_config so
    the executor can instantiate tasks without hitting real task code.
    Command names are derived from the config itself, so fixture renames
    never cause silent mismatches here.

    notification_manager defaults to a MagicMock() - _create_task() now
    passes it to every task unconditionally, and without a default here
    the lazy property would construct a real NotificationManager() (and
    its real notify-send subprocess check) on every execute_task() call
    in this file.

    progress defaults to None; when set, it is overlaid onto the bundle with
    dataclasses.replace. An explicit None must not be passed into the dataclass
    field - a default_factory only applies to omitted fields, so a literal None
    would defeat the null-object default and disable progress reporting.
    NoOpProgress has no expensive construction to guard against anyway,
    unlike NotificationManager's real notify-send subprocess check.
    """
    loader = MagicMock(spec=ConfigLoader)
    loader.load_tasks.return_value = tasks_config
    loader.save_state = MagicMock()  # suppress filesystem writes

    task_registry = TaskRegistry(
        tuple(
            TaskDescriptor(name=task_config.name, task_class=task_class)
            for task_config in tasks_config.tasks.values()
        )
    )

    deps = TaskDependencies(
        interaction=interaction,
        notification_manager=notification_manager or MagicMock(spec=NotificationManager),
    )
    if progress is not None:
        deps = replace(deps, progress=progress)

    return TaskExecutor(
        config_loader=loader,
        settings=AppSettings(user=user),
        state=state,
        task_registry=task_registry,
        deps=deps,
        user_context=user_context or MagicMock(spec=UserContext),
    )


# ---------------------------------------------------------------------------
# notification_manager lazy property
# ---------------------------------------------------------------------------


class TestNotificationManagerProperty:
    """
    Mirrors AppContext's settings/executor laziness and BaseTask's own
    interaction-defaulting pattern - NotificationManager() does a real
    subprocess check, so it must not run until actually needed.
    """

    def test_returns_injected_instance(self, mock_manager_class: MagicMock):
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
            deps=TaskDependencies(notification_manager=mock_manager_class.return_value),
        )

        assert executor.notification_manager is mock_manager_class.return_value

    def test_not_constructed_until_first_access(self, mock_manager_class: MagicMock):

        TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
        )

        mock_manager_class.assert_not_called()

    def test_lazily_constructs_when_not_injected(self, mock_manager_class: MagicMock):
        mock_manager: MagicMock = mock_manager_class.return_value
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
        )

        result = executor.notification_manager

        mock_manager_class.assert_called_once()
        assert result is mock_manager

    def test_constructs_with_target_user_from_context(self, mock_manager_class: MagicMock):
        """Root-launched runs need the target user so notify-send can be re-executed as them."""
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
            user_context=UserContext(archcare_user="alice"),
        )

        _ = executor.notification_manager

        mock_manager_class.assert_called_once_with(target_user="alice")

    def test_lazy_construction_is_cached(self, mock_manager_class: MagicMock):
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
        )

        first = executor.notification_manager
        second = executor.notification_manager

        assert first is second
        mock_manager_class.assert_called_once()


# ---------------------------------------------------------------------------
# user_context construction
# ---------------------------------------------------------------------------


class TestUserContextConstruction:
    def test_uses_injected_user_context(self):
        mock_user_context = MagicMock(spec=UserContext)
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
            user_context=mock_user_context,
        )

        assert executor.user_context is mock_user_context

    def test_defaults_to_user_context_from_env(self, mocker):
        mock_user_context_class: MagicMock = mocker.patch(f"{_MODULE}.UserContext")

        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
        )

        mock_user_context_class.from_env.assert_called_once()
        assert executor.user_context is mock_user_context_class.from_env.return_value


# ---------------------------------------------------------------------------
# progress construction
# ---------------------------------------------------------------------------


class TestProgressConstruction:
    """Mirrors TestUserContextConstruction - same injected-vs-default shape."""

    def test_uses_injected_progress(self):
        mock_progress = MagicMock(spec=TaskProgress)
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
            deps=TaskDependencies(progress=mock_progress),
        )

        assert executor._progress is mock_progress

    def test_defaults_to_noop_progress(self):
        executor = TaskExecutor(
            config_loader=MagicMock(spec=ConfigLoader),
            settings=AppSettings(),
            state=AppState(),
            task_registry=_EMPTY_REGISTRY,
        )

        assert isinstance(executor._progress, NoOpProgress)


# ---------------------------------------------------------------------------
# _create_task
# ---------------------------------------------------------------------------


class TestCreateTask:
    def test_task_receives_notification_manager(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
        mock_manager_class: MagicMock,
    ):
        interaction = RecordingInteraction()
        mock_manager = mock_manager_class.return_value
        executor = _make_executor(
            tasks_config, fresh_state, interaction, notification_manager=mock_manager
        )

        task_config = tasks_config.get_task(automated_task.name)
        task = executor._create_task(task_config)

        assert task.notification_manager is mock_manager

    def test_task_receives_progress(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction()
        mock_progress = MagicMock(spec=TaskProgress)
        executor = _make_executor(tasks_config, fresh_state, interaction, progress=mock_progress)

        task_config = tasks_config.get_task(automated_task.name)
        task = executor._create_task(task_config)

        assert task.progress is mock_progress


# ---------------------------------------------------------------------------
# Disabled-task branch
# ---------------------------------------------------------------------------


class TestHandleDisabledTask:
    """_handle_disabled_task is exercised when enabled=False in the config."""

    def test_notify_called_when_task_is_disabled(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config_with_disabled, fresh_state, interaction)

        executor.execute_task(disabled_task.name)

        assert len(interaction.notifications) > 0
        assert any("disabled" in msg.lower() for msg, _ in interaction.notifications)

    def test_confirm_called_exactly_once_in_interactive_mode(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config_with_disabled, fresh_state, interaction)

        executor.execute_task(disabled_task.name)

        assert len(interaction.confirmations) == 1

    def test_user_declined_returns_user_cancelled(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config_with_disabled, fresh_state, interaction)

        result = executor.execute_task(disabled_task.name)

        assert result.is_skipped()
        assert result.skip_reason == SkipReason.USER_CANCELLED

    def test_user_confirmed_task_actually_executes(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=True)
        executor = _make_executor(tasks_config_with_disabled, fresh_state, interaction)

        result = executor.execute_task(disabled_task.name)

        assert result.is_success()

    def test_systemd_mode_skips_without_prompting(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=True)
        mock_user_context = MagicMock(spec=UserContext)
        mock_user_context.is_interactive = False
        executor = _make_executor(
            tasks_config_with_disabled,
            fresh_state,
            interaction,
            user_context=mock_user_context,
        )

        result = executor.execute_task(disabled_task.name)

        assert len(interaction.confirmations) == 0
        assert result.is_skipped()
        assert result.skip_reason == SkipReason.DISABLED


# ---------------------------------------------------------------------------
# Not-due branch
# ---------------------------------------------------------------------------


class TestHandleNotDueTask:
    """_handle_due_task is exercised when the task has a future next_due."""

    def test_notify_called_when_task_is_not_due(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config, state_with_recent_run, interaction)

        executor.execute_task(automated_task.name)

        assert len(interaction.notifications) > 0
        assert any("not due" in msg.lower() for msg, _ in interaction.notifications)

    def test_user_declined_returns_user_cancelled(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config, state_with_recent_run, interaction)

        result = executor.execute_task(automated_task.name)

        assert result.is_skipped()
        assert result.skip_reason == SkipReason.USER_CANCELLED

    def test_user_confirmed_task_actually_executes(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=True)
        executor = _make_executor(tasks_config, state_with_recent_run, interaction)

        result = executor.execute_task(automated_task.name)

        assert result.is_success()

    def test_systemd_mode_skips_without_prompting(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=True)
        mock_user_context = MagicMock(spec=UserContext)
        mock_user_context.is_interactive = False
        executor = _make_executor(
            tasks_config,
            state_with_recent_run,
            interaction,
            user_context=mock_user_context,
        )

        result = executor.execute_task(automated_task.name)

        assert len(interaction.confirmations) == 0
        assert result.is_skipped()
        assert result.skip_reason == SkipReason.NOT_DUE


# ---------------------------------------------------------------------------
# Force flag
# ---------------------------------------------------------------------------


class TestForceFlag:
    """force=True bypasses both the disabled check and the due check."""

    def test_force_runs_disabled_task_without_prompting(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config_with_disabled, fresh_state, interaction)

        result = executor.execute_task(disabled_task.name, force=True)

        assert result.is_success()
        assert len(interaction.confirmations) == 0

    def test_force_runs_not_due_task_without_prompting(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config, state_with_recent_run, interaction)

        result = executor.execute_task(automated_task.name, force=True)

        assert result.is_success()
        assert len(interaction.confirmations) == 0


# ---------------------------------------------------------------------------
# _update_state
# ---------------------------------------------------------------------------


class TestUpdateState:
    """
    _update_state is called at the end of every execute_task() path.
    Tests verify save_state, next_due calculation, and the chown guard.
    """

    # -- save_state ----------------------------------------------------------

    def test_save_state_called_after_successful_run(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction()
        executor = _make_executor(tasks_config, fresh_state, interaction)

        executor.execute_task(automated_task.name)

        executor.config_loader.save_state.assert_called_once()  # ty:ignore[unresolved-attribute]

    def test_save_state_called_even_when_skipped(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        """State must be persisted for skipped tasks so the scheduler stays
        in sync — verifies the update path runs regardless of outcome."""
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config, state_with_recent_run, interaction)

        executor.execute_task(automated_task.name)

        executor.config_loader.save_state.assert_called_once()  # ty:ignore[unresolved-attribute]

    # -- next_due calculation ------------------------------------------------

    def test_successful_run_sets_next_due_in_future(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction()
        executor = _make_executor(tasks_config, fresh_state, interaction)

        executor.execute_task(automated_task.name)

        task_state = fresh_state.get_task_state(automated_task.name)
        assert task_state.next_due is not None
        assert task_state.next_due > datetime.now()

    def test_successful_next_due_respects_task_frequency(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        interaction = RecordingInteraction()
        executor = _make_executor(tasks_config, fresh_state, interaction)

        before = datetime.now()
        executor.execute_task(automated_task.name)
        after = datetime.now()

        task_state = fresh_state.get_task_state(automated_task.name)
        expected_min = before + timedelta(days=automated_task.frequency)
        expected_max = after + timedelta(days=automated_task.frequency)
        assert task_state.next_due is not None
        assert expected_min <= task_state.next_due <= expected_max

    def test_skipped_not_due_preserves_existing_next_due(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        """NOT_DUE skip must not overwrite the previously calculated next_due."""
        original_next_due = state_with_recent_run.get_task_state(automated_task.name).next_due

        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config, state_with_recent_run, interaction)
        executor.execute_task(automated_task.name)

        task_state = state_with_recent_run.get_task_state(automated_task.name)
        assert task_state.next_due == original_next_due

    def test_disabled_skip_sets_next_due_to_none(
        self,
        tasks_config_with_disabled: TasksConfig,
        fresh_state: AppState,
        disabled_task: TaskConfig,
    ):
        """Disabled tasks have no schedule, so next_due should be None."""
        interaction = RecordingInteraction(confirm_response=False)
        executor = _make_executor(tasks_config_with_disabled, fresh_state, interaction)
        executor.execute_task(disabled_task.name)

        task_state = fresh_state.get_task_state(disabled_task.name)
        assert task_state.next_due is None

    @pytest.mark.parametrize(
        "reason",
        [
            SkipReason.DEPENDENCY_FAILED,
            SkipReason.USER_CANCELLED,
            SkipReason.REBOOT_REQUIRED,
            SkipReason.MIRRORLIST_STALE,
        ],
    )
    def test_blocking_skips_preserve_next_due(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
        reason: SkipReason,
    ):
        original = state_with_recent_run.get_task_state(automated_task.name).next_due
        executor = _make_executor(tasks_config, state_with_recent_run, RecordingInteraction())
        result = skipped("blocked", skip_reason=reason)

        assert executor._calculate_next_due(result, automated_task) == original

    @pytest.mark.parametrize(
        "reason",
        [
            SkipReason.DEPENDENCY_FAILED,
            SkipReason.USER_CANCELLED,
            SkipReason.REBOOT_REQUIRED,
            SkipReason.MIRRORLIST_STALE,
        ],
    )
    def test_blocking_skips_on_fresh_state_stay_due(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
        reason: SkipReason,
    ):
        """With no prior next_due, a blocking skip must not postpone the first retry."""
        executor = _make_executor(tasks_config, fresh_state, RecordingInteraction())
        before = datetime.now()

        next_due = executor._calculate_next_due(
            skipped("blocked", skip_reason=reason), automated_task
        )

        assert next_due is not None
        assert before <= next_due <= datetime.now()

    def test_first_dependency_failed_skip_leaves_task_due(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        """A never-run task skipped by pre_check stays due for the next scheduler tick."""
        executor = _make_executor(
            tasks_config,
            fresh_state,
            RecordingInteraction(),
            task_class=DependencyFailedTask,
        )
        executor.execute_task(automated_task.name)

        task_state = fresh_state.get_task_state(automated_task.name)
        assert task_state.next_due is not None
        schedule = TaskScheduler(tasks_config, fresh_state).get_schedule_info(automated_task.name)
        assert schedule.is_due is True

    def test_first_failure_leaves_task_due(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        """A never-run task whose first run fails stays due instead of waiting a full cycle."""
        executor = _make_executor(
            tasks_config,
            fresh_state,
            RecordingInteraction(),
            task_class=FailingTask,
        )
        executor.execute_task(automated_task.name)

        task_state = fresh_state.get_task_state(automated_task.name)
        assert task_state.next_due is not None
        schedule = TaskScheduler(tasks_config, fresh_state).get_schedule_info(automated_task.name)
        assert schedule.is_due is True

    def test_legacy_state_without_next_due_preserves_synthesized_schedule(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        """A legacy state with last_run but no next_due keeps the scheduler's inferred date."""
        task_state = fresh_state.get_task_state(automated_task.name)
        task_state.last_run = datetime.now()
        task_state.last_status = TaskStatus.SUCCESS
        expected = task_state.last_run + timedelta(days=automated_task.frequency)
        executor = _make_executor(tasks_config, fresh_state, RecordingInteraction())

        result = skipped("Not due", skip_reason=SkipReason.NOT_DUE)

        assert executor._calculate_next_due(result, automated_task) == expected

    def test_no_work_needed_skip_advances_next_due(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        """NO_WORK_NEEDED skip should advance next_due like a successful check."""
        interaction = RecordingInteraction()
        executor = _make_executor(tasks_config, fresh_state, interaction)

        # Manually inject a NO_WORK_NEEDED result state
        result = skipped("No work needed", skip_reason=SkipReason.NO_WORK_NEEDED)
        # Test _calculate_next_due directly
        next_due = executor._calculate_next_due(result, automated_task)

        assert next_due is not None
        assert next_due > datetime.now()

    def test_no_work_needed_skip_stops_task_being_due(
        self,
        tasks_config: TasksConfig,
        state_with_recent_run: AppState,
        automated_task: TaskConfig,
    ):
        """A past next_due from an earlier SUCCESS must not keep the task overdue forever."""
        task_state = state_with_recent_run.get_task_state(automated_task.name)
        task_state.next_due = datetime.now() - timedelta(days=5)
        scheduler = TaskScheduler(tasks_config, state_with_recent_run)
        assert scheduler.get_schedule_info(automated_task.name).is_due  # precondition

        executor = _make_executor(
            tasks_config, state_with_recent_run, RecordingInteraction(), task_class=NoWorkTask
        )
        executor.execute_task(automated_task.name)

        assert not scheduler.get_schedule_info(automated_task.name).is_due

    # -- chown delegation ----------------------------------------------------

    def test_chown_if_root_called_with_state_file_and_parent(
        self,
        tasks_config: TasksConfig,
        fresh_state: AppState,
        automated_task: TaskConfig,
    ):
        mock_user_context = MagicMock(spec=UserContext)
        interaction = RecordingInteraction()
        executor = _make_executor(
            tasks_config, fresh_state, interaction, user_context=mock_user_context
        )

        executor.execute_task(automated_task.name)

        state_file = executor.settings.state_file
        mock_user_context.chown_if_root.assert_called_once_with(state_file, state_file.parent)
