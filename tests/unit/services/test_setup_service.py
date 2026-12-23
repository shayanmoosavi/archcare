"""Unit tests for ConfigService and TimerService."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from _pytest.monkeypatch import MonkeyPatch

from archcare.config import AppSettings, TaskConfig
from archcare.services.exceptions import SystemdReloadError
from archcare.services.responses import DependencyCheckResponse
from archcare.services.setup_service import ConfigService, TimerService

_MODULE = "archcare.services.setup_service"
_PATCH_SYSTEMCTL = f"{_MODULE}.run_systemctl"
_PATCH_RUN_COMMAND = f"{_MODULE}.run_command"
_PATCH_CHECK_COMMAND_EXISTS = f"{_MODULE}.check_command_exists"
_PATCH_IS_PACKAGE_INSTALLED = f"{_MODULE}.is_package_installed"

# Expected required packages
EXPECTED_REQUIRED_COUNT = 3

# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------


def _systemctl_result(success: bool, stdout: str = "") -> MagicMock:
    result = MagicMock()
    result.success = success
    result.stdout = stdout
    return result


@pytest.fixture
def timer_service(
    tmp_path: Path, mock_executor: MagicMock, monkeypatch: MonkeyPatch
) -> TimerService:
    """
    TimerService with SYSTEMD_DIR redirected to tmp_path.

    Patching the class attribute before construction is essential because
    __init__ derives service_file and timer_file from SYSTEMD_DIR at that
    point — patching after construction would leave the paths pointing at
    the real /etc/systemd/system.
    """
    monkeypatch.setattr(TimerService, "SYSTEMD_DIR", tmp_path)
    return TimerService(mock_executor, user="alice", home_dir=str(tmp_path / "home"), uid="1000")


@pytest.fixture
def mock_create_config(mocker) -> MagicMock:
    return mocker.patch(
        f"{_MODULE}.create_default_config_files",
        return_value=(["settings", "tasks", "ignored"], []),
    )


# ---------------------------------------------------------------------------
# ConfigService
# ---------------------------------------------------------------------------


class TestConfigService:
    def test_default_config_dir_is_under_home(self):
        service = ConfigService()
        assert service.config_dir == AppSettings().home_dir / ".config/archcare"

    def test_custom_config_dir_is_accepted(self, tmp_path: Path):
        service = ConfigService(config_dir=tmp_path)
        assert service.config_dir == tmp_path

    def test_check_existing_returns_empty_when_dir_absent(self, tmp_path: Path):
        service = ConfigService(config_dir=tmp_path / "nonexistent")
        assert service.check_existing() == []

    def test_check_existing_returns_empty_when_dir_has_no_toml(self, tmp_path: Path):
        config_dir: Path = tmp_path / "archcare"
        config_dir.mkdir()
        (config_dir / "readme.txt").touch()
        service = ConfigService(config_dir=config_dir)
        assert service.check_existing() == []

    def test_check_existing_finds_toml_files(self, tmp_path: Path):
        config_dir: Path = tmp_path / "archcare"
        config_dir.mkdir()
        (config_dir / "settings.toml").touch()
        (config_dir / "tasks.toml").touch()
        EXPECTED_FILE_COUNT = 2
        service = ConfigService(config_dir=config_dir)
        found = service.check_existing()
        assert len(found) == EXPECTED_FILE_COUNT

    def test_check_existing_excludes_non_toml_files(self, tmp_path: Path):
        config_dir: Path = tmp_path / "archcare"
        config_dir.mkdir()
        (config_dir / "settings.toml").touch()
        (config_dir / "readme.txt").touch()
        service = ConfigService(config_dir=config_dir)
        found = service.check_existing()
        assert all(f.suffix == ".toml" for f in found)

    @pytest.mark.usefixtures("mock_create_config")
    def test_initialize_returns_response_with_correct_values(self, tmp_path: Path):
        result = ConfigService(config_dir=tmp_path).initialize()
        assert result.config_dir == tmp_path
        assert result.created_files == ["settings", "tasks", "ignored"]
        assert result.skipped_files == []

    def test_initialize_calls_create_with_correct_dir(
        self, tmp_path: Path, mock_create_config: MagicMock
    ):
        ConfigService(config_dir=tmp_path).initialize()
        mock_create_config.assert_called_once_with(tmp_path, force=False)

    def test_initialize_reflects_force_flag(self, tmp_path: Path, mock_create_config: MagicMock):
        ConfigService(config_dir=tmp_path).initialize(force=True)
        assert mock_create_config.call_args.kwargs["force"] is True

    def test_check_dependencies_returns_response(self, mocker) -> None:
        mocker.patch(_PATCH_CHECK_COMMAND_EXISTS, return_value=True)
        mocker.patch(_PATCH_IS_PACKAGE_INSTALLED, return_value=True)

        result = ConfigService.check_dependencies()

        assert isinstance(result, DependencyCheckResponse)

    def test_check_dependencies_required_are_present(self, mocker) -> None:
        mocker.patch(_PATCH_CHECK_COMMAND_EXISTS, return_value=True)
        mocker.patch(_PATCH_IS_PACKAGE_INSTALLED, return_value=True)

        result = ConfigService.check_dependencies()

        assert all(pkg.installed for pkg in result.required)
        assert len(result.required) == EXPECTED_REQUIRED_COUNT
        assert [p.name for p in result.required] == ["paru", "pacman-contrib", "reflector"]

    def test_check_dependencies_conditional_are_present(self, mocker) -> None:
        mocker.patch(_PATCH_CHECK_COMMAND_EXISTS, return_value=True)
        mocker.patch(_PATCH_IS_PACKAGE_INSTALLED, return_value=True)

        EXPECTED_CONDITIONAL_COUNT = 2
        result = ConfigService.check_dependencies()

        assert all(pkg.installed for pkg in result.conditional)
        assert len(result.conditional) == EXPECTED_CONDITIONAL_COUNT
        assert [p.name for p in result.conditional] == ["snap-pac", "grub-btrfs"]

    def test_check_dependencies_reports_missing(self, mocker) -> None:
        mocker.patch(_PATCH_CHECK_COMMAND_EXISTS, return_value=False)
        mocker.patch(_PATCH_IS_PACKAGE_INSTALLED, return_value=False)

        result = ConfigService.check_dependencies()

        assert not any(pkg.installed for pkg in result.required)
        assert not any(pkg.installed for pkg in result.conditional)

    def test_check_dependencies_requires_reflector(self, mocker) -> None:
        mocker.patch(_PATCH_CHECK_COMMAND_EXISTS, return_value=True)
        mocker.patch(_PATCH_IS_PACKAGE_INSTALLED, return_value=True)

        result = ConfigService.check_dependencies()
        required = [p.name for p in result.required]
        assert len(result.required) == EXPECTED_REQUIRED_COUNT
        assert "reflector" in required


# ---------------------------------------------------------------------------
# TimerService.get_automated_tasks
# ---------------------------------------------------------------------------


class TestGetAutomatedTasks:
    def test_returns_only_automated_tasks(self, timer_service: TimerService):
        result = timer_service.get_automated_tasks()
        assert all(str(t.task_type) == "automated" for t in result.values())

    def test_automated_task_present(self, timer_service: TimerService, automated_task: TaskConfig):
        result = timer_service.get_automated_tasks()
        assert automated_task.name in result

    def test_manual_task_excluded(self, timer_service: TimerService, manual_task: TaskConfig):
        result = timer_service.get_automated_tasks()
        assert manual_task.name not in result


# ---------------------------------------------------------------------------
# TimerService.install_templates
# ---------------------------------------------------------------------------


class TestInstallTemplates:
    def test_dry_run_does_not_write_files(self, timer_service: TimerService):
        timer_service.install_templates(dry_run=True)
        assert not timer_service.timer_file.exists()
        assert not timer_service.service_file.exists()

    def test_dry_run_response_carries_flag(self, timer_service: TimerService):
        response = timer_service.install_templates(dry_run=True)
        assert response.dry_run is True

    def test_non_dry_run_writes_files(self, timer_service: TimerService):
        timer_service.install_templates(dry_run=False)
        assert timer_service.timer_file.exists()
        assert timer_service.service_file.exists()

    def test_service_file_contains_target_user(self, timer_service: TimerService):
        timer_service.install_templates(dry_run=False)
        assert "alice" in timer_service.service_file.read_text()

    def test_service_file_uses_correct_exec_start(self, timer_service: TimerService):
        """
        Regression: ExecStart must have the correct command signature
        (e.g., 'archcare task run'), because it's easy to forget to update the
        service file content after refactoring CLI.
        """
        timer_service.install_templates(dry_run=False)
        assert "archcare task run" in timer_service.service_file.read_text()

    def test_service_file_routes_notify_send_to_user_session_bus(self, timer_service: TimerService):
        """
        Regression: a root system service has no DBUS_SESSION_BUS_ADDRESS, and
        libnotify's fallback (autolaunch) fails without X11 $DISPLAY — so the
        target user's session bus address must be baked into the unit or
        desktop notifications sent from timer runs can never be delivered.
        """
        timer_service.install_templates(dry_run=False)
        content = timer_service.service_file.read_text()
        assert 'Environment="DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus"' in content
        assert 'Environment="XDG_RUNTIME_DIR=/run/user/1000"' in content

    def test_service_file_grants_journal_write_paths(self, timer_service: TimerService):
        """
        Regression: journal-cleanup needs write access to journal directories
        under ProtectSystem=strict, and the `-` prefix keeps the unit valid on
        volatile-journal systems where /var/log/journal is absent.
        """
        timer_service.install_templates(dry_run=False)
        content = timer_service.service_file.read_text()
        read_write_lines = [
            line for line in content.splitlines() if line.startswith("ReadWritePaths=")
        ]
        assert len(read_write_lines) == 1
        paths = read_write_lines[0].removeprefix("ReadWritePaths=").split()
        assert "-/var/log/journal" in paths
        assert "-/run/log/journal" in paths

    def test_uid_flows_from_constructor_into_service_template(
        self, tmp_path: Path, mock_executor: MagicMock, monkeypatch: MonkeyPatch
    ):
        """The uid is only known at setup time, so it comes from the caller."""
        monkeypatch.setattr(TimerService, "SYSTEMD_DIR", tmp_path)
        service = TimerService(
            mock_executor, user="bob", home_dir=str(tmp_path / "home"), uid="4242"
        )
        assert 'Environment="DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/4242/bus"' in (
            service._service_content
        )

    def test_response_carries_service_file_path(self, timer_service: TimerService):
        response = timer_service.install_templates(dry_run=False)
        assert response.service_file == timer_service.service_file

    def test_response_carries_timer_file_path(self, timer_service: TimerService):
        response = timer_service.install_templates(dry_run=False)
        assert response.timer_file == timer_service.timer_file


class TestReload:
    def test_dry_run_does_not_call_systemctl(
        self, timer_service: TimerService, monkeypatch: MonkeyPatch
    ):
        calls = []
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *a: calls.append(a))
        timer_service.reload(dry_run=True)
        assert not calls

    @pytest.mark.parametrize("dry_run", [True, False])
    def test_dry_run_parameter_flows_through_reload(
        self, timer_service: TimerService, monkeypatch: MonkeyPatch, dry_run
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(True))
        response = timer_service.reload(dry_run=dry_run)
        assert response.dry_run is dry_run

    def test_failed_daemon_reload_raises(
        self, timer_service: TimerService, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(False))
        with pytest.raises(SystemdReloadError):
            timer_service.reload(dry_run=False)


# ---------------------------------------------------------------------------
# TimerService.setup_timers
# ---------------------------------------------------------------------------


class TestSetupTimers:
    def test_dry_run_makes_no_systemctl_calls(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        calls = []
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *a: calls.append(a))
        timer_service.setup_timers({automated_task.name: automated_task}, dry_run=True, enable=True)
        assert not calls

    def test_enable_false_makes_no_systemctl_calls(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        calls = []
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *a: calls.append(a))
        timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=False, enable=False
        )
        assert not calls

    def test_skipped_run_has_empty_enabled_timers(
        self, timer_service: TimerService, automated_task: TaskConfig
    ):
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=True, enable=True
        )
        assert not response.enabled_timers

    def test_skipped_run_has_no_timer_status(
        self, timer_service: TimerService, automated_task: TaskConfig
    ):
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=True, enable=True
        )
        assert response.timer_status is None

    def test_enabled_response_has_one_entry_per_task(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(True, ""))
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=False, enable=True
        )
        assert len(response.enabled_timers) == 1

    def test_timer_name_follows_archcare_convention(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(True, ""))
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=False, enable=True
        )
        expected = f"archcare@{automated_task.name}.timer"
        assert response.enabled_timers[0].timer_name == expected

    def test_successful_enable_marked_in_response(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(True, ""))
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=False, enable=True
        )
        assert response.enabled_timers[0].enabled is True

    def test_failed_enable_marked_in_response(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(False))
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=False, enable=True
        )
        assert response.enabled_timers[0].enabled is False

    def test_timer_status_populated_from_list_timers_output(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        """The last run_systemctl call (list-timers) provides timer_status."""
        monkeypatch.setattr(
            _PATCH_SYSTEMCTL,
            lambda *_: _systemctl_result(True, f"archcare@{automated_task.name}.timer"),
        )
        response = timer_service.setup_timers(
            {automated_task.name: automated_task}, dry_run=False, enable=True
        )
        assert response.timer_status == f"archcare@{automated_task.name}.timer"

    def test_response_carries_automated_tasks(
        self, timer_service: TimerService, automated_task: TaskConfig, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setattr(_PATCH_SYSTEMCTL, lambda *_: _systemctl_result(True, ""))
        tasks = {automated_task.name: automated_task}
        response = timer_service.setup_timers(tasks, dry_run=False, enable=True)
        assert response.automated_tasks == tasks
