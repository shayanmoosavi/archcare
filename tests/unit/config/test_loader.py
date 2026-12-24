"""Unit tests for ConfigLoader and configuration initialization."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from _pytest.monkeypatch import MonkeyPatch

from archcare.config import (
    AppSettings,
    AppState,
    ConfigLoader,
    IgnoredServicesConfig,
    LogLevel,
    TasksConfig,
    TaskStatus,
    TaskType,
    create_default_config_files,
)

DEFAULT_CONFIG_FILES_COUNT = 3

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_home_dir(monkeypatch: MonkeyPatch, tmp_path: Path) -> Path:
    """
    Prevent AppSettings from hitting the real /home directory.
    By patching the property descriptor on the class, we force all derived
    paths (config, state, logs, reports) to safely build inside tmp_path.
    """
    home_dir: Path = tmp_path / "home/testuser"
    monkeypatch.setattr(AppSettings, "home_dir", property(lambda _: home_dir))
    return home_dir


@pytest.fixture
def config_dir(mock_home_dir: Path) -> Path:
    """Provides an isolated configuration directory."""
    d: Path = mock_home_dir / ".config/archcare"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def loader(config_dir: Path) -> ConfigLoader:
    """ConfigLoader instance bound to the temporary config directory."""
    return ConfigLoader(user="testuser", config_dir=config_dir)


@pytest.fixture
def state_file(tmp_path: Path) -> Path:
    """Explicit state file path in tmp_path passed to load_state/save_state."""
    return tmp_path / "state.json"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _w(path: Path, content: str) -> None:
    """Write content to path."""
    path.write_text(content)


# Minimal valid task block reused across test classes
_TASK_TOML = """\
[test-task]
type = "automated"
frequency = 7
description = "A test task"
enabled = true
"""

_BAD_TOML = "[[[ this is not valid toml"

# ---------------------------------------------------------------------------
# ConfigLoader.__init__
# ---------------------------------------------------------------------------


class TestConfigLoaderInit:
    def test_creates_config_dir_when_absent(self, tmp_path: Path):
        config_dir: Path = tmp_path / "new" / "archcare"
        ConfigLoader(config_dir=config_dir)
        assert config_dir.exists()

    def test_accepts_existing_config_dir(self, config_dir: Path):
        loader = ConfigLoader(config_dir=config_dir)
        assert loader.config_dir == config_dir


# ---------------------------------------------------------------------------
# Loading / Saving Tasks
# ---------------------------------------------------------------------------


class TestConfigLoaderTasks:
    def test_missing_file_returns_empty_config(self, loader: ConfigLoader):
        config: TasksConfig = loader.load_tasks()
        assert config.tasks == {}

    def test_empty_file_returns_empty_config(self, loader: ConfigLoader, config_dir: Path):
        tasks_file: Path = config_dir / "tasks.toml"
        tasks_file.touch()
        config: TasksConfig = loader.load_tasks(tasks_file)
        assert config.tasks == {}

    def test_toml_decode_error_returns_empty_config(self, loader: ConfigLoader, config_dir: Path):
        """A syntactically invalid TOML file should gracefully return empty tasks."""
        tasks_file: Path = config_dir / "tasks.toml"
        _w(tasks_file, _BAD_TOML)

        config: TasksConfig = loader.load_tasks()
        assert config.tasks == {}

    def test_validation_error_returns_empty_config(self, loader: ConfigLoader, config_dir: Path):
        """A valid TOML file with wrong schema types should return empty tasks."""
        # frequency = -1 fails TaskConfig validation
        _w(
            config_dir / "tasks.toml",
            """\
[bad-task]
type = "automated"
frequency = -1
description = "Bad"
enabled = true
""",
        )

        config: TasksConfig = loader.load_tasks()
        assert config.tasks == {}

    def test_valid_file_parses_single_task_correctly(self, loader: ConfigLoader, config_dir: Path):
        tasks_file: Path = config_dir / "tasks.toml"
        _w(tasks_file, _TASK_TOML)
        DEFAULT_AUTOMATED_FREQUENCY = 7

        config: TasksConfig = loader.load_tasks()
        assert "test-task" in config.tasks

        test_task = config.tasks["test-task"]
        assert test_task.task_type == TaskType.AUTOMATED
        assert test_task.frequency == DEFAULT_AUTOMATED_FREQUENCY
        assert test_task.description == "A test task"
        assert test_task.name == "test-task"
        assert test_task.enabled is True

    def test_loads_multiple_tasks(self, config_dir: Path, loader: ConfigLoader):
        _w(
            config_dir / "tasks.toml",
            _TASK_TOML
            + """\
[second-task]
type = "manual"
frequency = 30
description = "Second"
enabled = true
""",
        )
        EXPECTED_TASK_COUNT = 2

        assert len(loader.load_tasks().tasks) == EXPECTED_TASK_COUNT

    def test_save_and_load_roundtrip(self, config_dir: Path, loader: ConfigLoader):
        _w(config_dir / "tasks.toml", _TASK_TOML)
        changed = loader.load_tasks()
        changed.tasks["test-task"].frequency = 10
        loader.save_tasks(changed)
        EXPECTED_FREQUENCY = 10

        fresh_loader = ConfigLoader(user="testuser", config_dir=config_dir)
        loaded = fresh_loader.load_tasks()
        assert loaded.tasks["test-task"].frequency == EXPECTED_FREQUENCY

    def test_updates_an_existing_field_in_place(self, loader: ConfigLoader, config_dir: Path):
        _w(config_dir / "tasks.toml", _TASK_TOML)

        tasks_config = loader.load_tasks()
        tasks_config.tasks["test-task"].enabled = False
        loader.save_tasks(tasks_config)

        reloaded = loader.load_tasks()
        assert reloaded.tasks["test-task"].enabled is False

    def test_writes_type_alias_not_field_name(self, loader: ConfigLoader, config_dir: Path):
        """
        TaskConfig.task_type is aliased to "type" in TOML - a naive model_dump()
        without by_alias=True would write "task_type" instead and silently break
        the next load_tasks() call.
        """
        tasks_file = config_dir / "tasks.toml"
        _w(tasks_file, _TASK_TOML)

        tasks_config = loader.load_tasks()
        loader.save_tasks(tasks_config)

        content = tasks_file.read_text()
        assert "type = " in content
        assert "task_type" not in content

    def test_preserves_comments_on_an_existing_file(self, loader: ConfigLoader, config_dir: Path):
        tasks_file = config_dir / "tasks.toml"
        _w(tasks_file, "# A note about this task\n" + _TASK_TOML)

        tasks_config = loader.load_tasks()
        tasks_config.tasks["test-task"].frequency = 14
        loader.save_tasks(tasks_config)

        content = tasks_file.read_text()
        assert "# A note about this task" in content
        assert "frequency = 14" in content

    def test_first_write_bases_on_bundled_template_comments(
        self, loader: ConfigLoader, config_dir: Path
    ):
        assert not (config_dir / "tasks.toml").exists()

        # An empty TasksConfig still exercises the "no file yet" fallback -
        # the template's own tasks/comments should still come through since
        # nothing in `tasks_config.tasks` overwrites sections it doesn't name.
        loader.save_tasks(TasksConfig(tasks={}))

        content = (config_dir / "tasks.toml").read_text()
        assert "# Archcare Maintenance Tasks Configuration" in content


# ---------------------------------------------------------------------------
# Loading / Saving Ignored Services
# ---------------------------------------------------------------------------


class TestConfigLoaderIgnoredServices:
    def test_missing_file_returns_empty_list(self, loader: ConfigLoader):
        config = loader.load_ignored_services()
        assert config.services == []

    def test_empty_file_returns_empty_list(self, loader: ConfigLoader, config_dir: Path):
        services_file: Path = config_dir / "ignored-services.toml"
        services_file.touch()
        config = loader.load_ignored_services(services_file)
        assert config.services == []

    def test_valid_file_loads_services(self, loader: ConfigLoader, config_dir: Path):
        _w(
            config_dir / "ignored-services.toml",
            'services = ["nginx.service", "apache2.service"]\n',
        )
        config = loader.load_ignored_services()
        assert "apache2.service" in config.services

    def test_toml_decode_error_returns_empty_list(self, loader: ConfigLoader, config_dir: Path):
        _w(config_dir / "ignored-services.toml", _BAD_TOML)
        config = loader.load_ignored_services()
        assert config.services == []

    def test_validation_error_returns_empty_list(self, loader: ConfigLoader, config_dir: Path):
        # Should be a list of strings, passing an int
        _w(config_dir / "ignored-services.toml", "services = 123")

        config = loader.load_ignored_services()
        assert config.services == []

    def test_save_and_load_roundtrip(self, loader: ConfigLoader):
        ignored_services = IgnoredServicesConfig(services=["nginx.service"])
        loader.save_ignored_services(ignored_services)
        loaded = loader.load_ignored_services()

        assert loaded == ignored_services

    def test_preserves_comments_on_an_existing_file(self, loader: ConfigLoader, config_dir: Path):
        services_file = config_dir / "ignored-services.toml"
        _w(services_file, "# Noisy but harmless\nservices = []\n")

        config = loader.load_ignored_services()
        loader.save_ignored_services(
            IgnoredServicesConfig(services=[*config.services, "nginx.service"])
        )

        content = services_file.read_text()
        assert "# Noisy but harmless" in content
        assert "nginx.service" in content

    def test_first_write_bases_on_bundled_template_comments(
        self, loader: ConfigLoader, config_dir: Path
    ):
        assert not (config_dir / "ignored-services.toml").exists()

        loader.save_ignored_services(IgnoredServicesConfig(services=["nginx.service"]))

        content = (config_dir / "ignored-services.toml").read_text()
        assert "# Services to ignore in failed-services check" in content


# ---------------------------------------------------------------------------
# Loading / Saving Settings
# ---------------------------------------------------------------------------


class TestConfigLoaderSettings:
    def test_missing_file_returns_defaults(self, loader: ConfigLoader):
        settings = loader.load_settings()
        default_settings = loader.load_default_settings()
        assert settings == default_settings

    def test_empty_file_returns_defaults(self, loader: ConfigLoader, config_dir: Path):
        settings_file = config_dir / "settings.toml"
        settings_file.touch()

        settings = loader.load_settings()
        default_settings = loader.load_default_settings()
        assert settings == default_settings

    def test_toml_decode_error_returns_defaults(self, loader: ConfigLoader, config_dir: Path):
        _w(config_dir / "settings.toml", _BAD_TOML)

        settings = loader.load_settings()
        default_settings = loader.load_default_settings()
        assert settings == default_settings

    def test_validation_error_returns_defaults(self, loader: ConfigLoader, config_dir: Path):
        # Expected int
        _w(config_dir / "settings.toml", 'log_retention_days = "seven"\n')

        settings = loader.load_settings()
        # Should fallback gracefully rather than raising ValidationError
        assert isinstance(settings.log_retention_days, int)

    def test_valid_file_overrides_defaults(self, loader: ConfigLoader, config_dir: Path):
        settings_toml = """\
log_level = "DEBUG"
dry_run = true
"""
        _w(config_dir / "settings.toml", settings_toml)

        settings = loader.load_settings()
        assert settings.log_level == LogLevel.DEBUG
        assert settings.dry_run is True

    def test_parses_mirrorlist_section(self, loader: ConfigLoader, config_dir: Path):
        _w(
            config_dir / "settings.toml",
            """\
[mirrorlist]
country = "France"
protocol = "https"
sort = "age"
latest = 10
number_of_mirrors = 3
""",
        )
        EXPECTED_MIRROR_COUNT = 3
        settings = loader.load_settings()
        assert settings.mirrorlist.country == "France"
        assert settings.mirrorlist.number_of_mirrors == EXPECTED_MIRROR_COUNT

    def test_falls_back_to_defaults_on_invalid_value(self, loader: ConfigLoader, config_dir: Path):
        _w(config_dir / "settings.toml", 'log_level = "VERBOSE"\n')
        assert loader.load_settings().log_level.value == "INFO"

    def test_parses_maintenance_check_section(self, loader: ConfigLoader, config_dir: Path):
        _w(
            config_dir / "settings.toml",
            """\
[maintenance_check]
output_mode = "file"
require_acknowledgment = false
""",
        )
        settings = loader.load_settings()
        assert settings.maintenance_check.output_mode == "file"
        assert settings.maintenance_check.require_acknowledgment is False

    def test_invalid_maintenance_check_thresholds_fall_back_to_defaults(
        self, loader: ConfigLoader, config_dir: Path
    ):
        """The cross-field rule (warning < critical) is enforced by a model
        validator; a section violating it must fall back to full defaults."""
        _w(
            config_dir / "settings.toml",
            """\
[maintenance_check]
critical_threshold_days = 7
warning_threshold_days = 7
""",
        )

        settings = loader.load_settings()
        default_settings = loader.load_default_settings()

        assert settings == default_settings

    def test_parses_journal_cleanup_section(self, loader: ConfigLoader, config_dir: Path):
        """Without a loader mapping this section would be silently ignored."""
        EXPECTED_VACUUM_DAYS = 14
        EXPECTED_MIN_USAGE_MB = 250

        _w(
            config_dir / "settings.toml",
            """\
[journal_cleanup]
vacuum_days = 14
rotate_first = false
min_usage_mb = 250
""",
        )

        settings = loader.load_settings()

        assert settings.journal_cleanup.vacuum_days == EXPECTED_VACUUM_DAYS
        assert settings.journal_cleanup.rotate_first is False
        assert settings.journal_cleanup.min_usage_mb == EXPECTED_MIN_USAGE_MB

    def test_invalid_journal_cleanup_falls_back_to_defaults(
        self, loader: ConfigLoader, config_dir: Path
    ):
        _w(
            config_dir / "settings.toml",
            """\
[journal_cleanup]
vacuum_days = 0
""",
        )

        settings = loader.load_settings()

        assert settings == loader.load_default_settings()

    def test_updates_cached_settings_after_loading(self, loader: ConfigLoader, config_dir: Path):
        TEST_LOG_RETENTION = 99
        _w(config_dir / "settings.toml", f"log_retention_days = {TEST_LOG_RETENTION}\n")
        loader.load_settings()
        assert loader._settings.log_retention_days == TEST_LOG_RETENTION

    def test_save_and_load_roundtrip(self, loader: ConfigLoader, config_dir: Path):
        settings = AppSettings(user="testuser", log_level=LogLevel.WARNING, dry_run=True)
        loader.save_settings(settings)

        fresh_loader = ConfigLoader(user="testuser", config_dir=config_dir)
        loaded = fresh_loader.load_settings()

        assert loaded.log_level == LogLevel.WARNING
        assert loaded.dry_run is True

    def test_save_does_not_write_user_field(self, loader: ConfigLoader, config_dir: Path):
        """
        Regression test for the stray-user-field bug: load_settings() never
        reads "user" back from the file, so it should never be written.
        """
        loader.save_settings(AppSettings(user="testuser"))

        content = (config_dir / "settings.toml").read_text()
        assert "user" not in content

    def test_save_preserves_comments_on_an_existing_file(
        self, loader: ConfigLoader, config_dir: Path
    ):
        settings_file = config_dir / "settings.toml"
        _w(
            settings_file,
            '# A comment a user wrote themselves\nlog_level = "INFO"\ndry_run = false\n',
        )

        settings = loader.load_settings()
        settings.dry_run = True
        loader.save_settings(settings)

        content = settings_file.read_text()
        assert "# A comment a user wrote themselves" in content
        assert "dry_run = true" in content

    def test_save_on_first_write_bases_on_bundled_template_comments(
        self, loader: ConfigLoader, config_dir: Path
    ):
        """
        No settings.toml exists yet - the save should start from the
        bundled config file (with its guiding comments) rather than
        a blank document, per _load_document's fallback.
        """
        assert not (config_dir / "settings.toml").exists()

        loader.save_settings(AppSettings(user="testuser"))

        content = (config_dir / "settings.toml").read_text()
        assert "# Global Settings" in content  # from the bundled template
        assert "# Mirrorlist Update Settings" in content


# ---------------------------------------------------------------------------
# Loading / Saving State
# ---------------------------------------------------------------------------


class TestStateManagement:
    def test_returns_fresh_state_when_file_absent(self, loader: ConfigLoader, state_file: Path):
        state = loader.load_state(state_file=state_file)
        assert isinstance(state, AppState)
        assert state.tasks == {}

    def test_returns_fresh_state_on_corrupt_json(self, loader: ConfigLoader, state_file: Path):
        state_file.write_text("{{{ not json")
        assert loader.load_state(state_file=state_file).tasks == {}

    def test_returns_fresh_state_on_invalid_structure(self, loader: ConfigLoader, state_file: Path):
        # tasks should be a dict; passing a string triggers ValidationError
        state_file.write_text('{"tasks": "should be a dict not a string"}')
        result = loader.load_state(state_file=state_file)
        assert isinstance(result, AppState)
        assert result.tasks == {}

    def test_round_trip_preserves_last_status(self, loader: ConfigLoader, state_file: Path):
        state = AppState()
        state.update_task_state(
            task_name="test-task",
            status=TaskStatus.SUCCESS,
            next_due=datetime.now() + timedelta(days=7),
            error=None,
            skip_reason=None,
        )
        loader.save_state(state, state_file=state_file)

        reloaded = loader.load_state(state_file=state_file)
        assert reloaded.get_task_state("test-task").last_status == TaskStatus.SUCCESS

    def test_round_trip_preserves_run_count(self, loader: ConfigLoader, state_file: Path):
        state = AppState()
        for _ in range(3):
            state.update_task_state(
                task_name="test-task",
                status=TaskStatus.SUCCESS,
                next_due=None,
                error=None,
                skip_reason=None,
            )
        loader.save_state(state, state_file=state_file)
        EXPECTED_RUN_COUNT = 3

        reloaded = loader.load_state(state_file=state_file)
        assert reloaded.get_task_state("test-task").run_count == EXPECTED_RUN_COUNT

    def test_save_creates_parent_directory(self, loader: ConfigLoader, tmp_path: Path):
        nested = tmp_path / "deep" / "nested" / "state.json"
        loader.save_state(AppState(), state_file=nested)
        assert nested.exists()

    def test_saved_file_is_valid_json(self, loader: ConfigLoader, state_file: Path):
        loader.save_state(AppState(), state_file=state_file)
        data = json.loads(state_file.read_text())
        assert "tasks" in data
        assert "last_updated" in data


# ---------------------------------------------------------------------------
# create_default_config_files
# ---------------------------------------------------------------------------


class TestCreateDefaultConfigFiles:
    def test_creates_all_default_files_when_they_are_absent(self, tmp_path: Path):
        create_default_config_files(tmp_path)

        assert (tmp_path / "tasks.toml").exists()
        assert (tmp_path / "ignored-services.toml").exists()
        assert (tmp_path / "settings.toml").exists()

    def test_created_files_are_returned(self, tmp_path: Path):
        created, _ = create_default_config_files(tmp_path)
        assert len(created) == DEFAULT_CONFIG_FILES_COUNT
        assert tmp_path / "tasks.toml" in created
        assert tmp_path / "ignored-services.toml" in created
        assert tmp_path / "settings.toml" in created

    def test_created_files_are_skipped(self, tmp_path: Path):
        # Delibrately calling it twice
        create_default_config_files(tmp_path)
        _, skipped = create_default_config_files(tmp_path)

        assert len(skipped) == DEFAULT_CONFIG_FILES_COUNT
        assert tmp_path / "tasks.toml" in skipped
        assert tmp_path / "ignored-services.toml" in skipped
        assert tmp_path / "settings.toml" in skipped

    @pytest.mark.parametrize("filename", ["tasks.toml", "ignored-services.toml", "settings.toml"])
    def test_does_not_overwrite_existing_files_without_force(self, tmp_path: Path, filename: str):
        sentinel = "sentinel content"
        (tmp_path / filename).write_text(sentinel)
        created, skipped = create_default_config_files(tmp_path, force=False)

        assert (tmp_path / filename).read_text() == sentinel
        assert tmp_path / filename not in created
        assert tmp_path / filename in skipped

    @pytest.mark.parametrize("filename", ["tasks.toml", "ignored-services.toml", "settings.toml"])
    def test_overwrites_existing_files_with_force(self, tmp_path: Path, filename: str):
        sentinel = "sentinel content"
        (tmp_path / filename).write_text(sentinel)
        create_default_config_files(tmp_path, force=True)

        assert (tmp_path / filename).read_text() != sentinel

    def test_creates_config_dir_when_absent(self, tmp_path: Path):
        config_dir = tmp_path / "new" / "archcare"
        create_default_config_files(config_dir)
        assert config_dir.exists()

    def test_created_settings_toml_is_valid_toml(self, tmp_path: Path):
        import tomllib

        create_default_config_files(tmp_path)
        with open(tmp_path / "settings.toml", "rb") as f:
            data = tomllib.load(f)
        assert isinstance(data, dict)

    def test_created_tasks_toml_is_valid_toml(self, tmp_path: Path):
        import tomllib

        create_default_config_files(tmp_path)
        with open(tmp_path / "tasks.toml", "rb") as f:
            data = tomllib.load(f)
        assert isinstance(data, dict)

    def test_created_ignored_services_toml_is_valid_toml(self, tmp_path: Path):
        import tomllib

        create_default_config_files(tmp_path)
        with open(tmp_path / "ignored-services.toml", "rb") as f:
            data = tomllib.load(f)
        assert isinstance(data, dict)
