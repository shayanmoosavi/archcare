"""Unit tests for config/logging.py."""

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from _pytest.monkeypatch import MonkeyPatch

from archcare.config.enums import LogLevel
from archcare.config.logging import setup_logging
from archcare.config.models import AppSettings
from archcare.config.user import UserContext

_MODULE = "archcare.config.logging"
_EXPECTED_TWO_HANDLERS = 2


# ---------------------------------------------------------------------------
# Fixtures and Helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_logger(mocker) -> MagicMock:
    return mocker.patch(f"{_MODULE}.logger")


@pytest.fixture(autouse=True)
def no_chown(mocker) -> MagicMock:
    """Keep setup_logging from touching ownership when tests run as root."""
    return mocker.patch.object(UserContext, "chown_if_root")


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: MonkeyPatch) -> AppSettings:
    monkeypatch.setattr(AppSettings, "home_dir", property(lambda _: tmp_path / "home"))
    return AppSettings()


def _stderr_calls(mock_logger: MagicMock) -> list:
    return [call for call in mock_logger.add.call_args_list if call.args[0] is sys.stderr]


# ---------------------------------------------------------------------------
# setup_logging
# ---------------------------------------------------------------------------


class TestSetupLoggingHandlers:
    def test_interactive_non_devel_installs_only_file_handler(
        self, settings: AppSettings, mock_logger: MagicMock
    ):
        setup_logging(settings)

        mock_logger.remove.assert_called_once()
        mock_logger.add.assert_called_once()
        assert mock_logger.add.call_args.args[0] == settings.log_dir / "archcare.log"
        assert _stderr_calls(mock_logger) == []

    def test_devel_adds_colorized_info_stderr_handler(
        self, settings: AppSettings, mock_logger: MagicMock
    ):
        setup_logging(settings, devel_mode=True)

        stderr_calls = _stderr_calls(mock_logger)
        assert len(stderr_calls) == 1
        assert stderr_calls[0].kwargs["level"] == LogLevel.INFO.value
        assert stderr_calls[0].kwargs["colorize"] is True
        assert len(mock_logger.add.call_args_list) == _EXPECTED_TWO_HANDLERS

    def test_headless_non_devel_adds_error_only_plain_stderr_handler(
        self, settings: AppSettings, mock_logger: MagicMock, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setenv("ARCHCARE_USER", "alice")

        setup_logging(settings)

        stderr_calls = _stderr_calls(mock_logger)
        assert len(stderr_calls) == 1
        kwargs = stderr_calls[0].kwargs
        assert kwargs["level"] == LogLevel.ERROR.value
        assert kwargs["colorize"] is False
        assert "{message}" in kwargs["format"]
        assert len(mock_logger.add.call_args_list) == _EXPECTED_TWO_HANDLERS

    def test_headless_devel_does_not_add_duplicate_error_handler(
        self, settings: AppSettings, mock_logger: MagicMock, monkeypatch: MonkeyPatch
    ):
        monkeypatch.setenv("ARCHCARE_USER", "alice")

        setup_logging(settings, devel_mode=True)

        stderr_calls = _stderr_calls(mock_logger)
        assert len(stderr_calls) == 1
        assert stderr_calls[0].kwargs["level"] == LogLevel.INFO.value
        assert stderr_calls[0].kwargs["colorize"] is True
        assert len(mock_logger.add.call_args_list) == _EXPECTED_TWO_HANDLERS

    def test_file_handler_uses_settings_level_and_retention(
        self, settings: AppSettings, mock_logger: MagicMock
    ):
        setup_logging(settings)

        kwargs = mock_logger.add.call_args.kwargs
        assert kwargs["level"] == settings.log_level.value
        assert kwargs["retention"] == f"{settings.log_retention_days} days"
