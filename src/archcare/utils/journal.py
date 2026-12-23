"""
Systemd journal inspection and cleanup utilities for Archcare.

Provides read-only helpers to measure and parse journal disk usage and detect persistent journal
storage, plus a privileged cleanup helper that rotates and vacuums the journal. Reads are
unprivileged and go through [`run_command`][]; writes rotate and vacuum journal files, which are
root-owned, so [`vacuum_journal`][] goes through [`run_command_with_sudo`][]. This split keeps
measurement safe to call from any user context while confining privilege to the mutating operation.

See Also:
    [`archcare.utils.system`][]: Subprocess wrappers and [`CommandResult`][].
"""

import re
from pathlib import Path

from loguru import logger

from .system import CommandOptions, CommandResult, run_command, run_command_with_sudo

JOURNAL_DIR = Path("/var/log/journal")

_JOURNAL_SIZE_RE = re.compile(r"take up\s+(\d+(?:\.\d+)?)\s*([BKMGT])")
_SIZE_UNITS = {
    "B": 1,
    "K": 1024,
    "M": 1024**2,
    "G": 1024**3,
    "T": 1024**4,
}


def parse_journal_size(output: str) -> int | None:
    """
    Parse the byte size reported by `journalctl --disk-usage`.

    Matches the `take up <number><unit>` segment using binary (1024-based) units
    `B`, `K`, `M`, `G`, and `T`.

    Args:
        output (str): Raw stdout from `journalctl --disk-usage`.

    Returns:
        (int | None): Size in bytes, or `None` if the output cannot be parsed.

    Examples:
        >>> parse_journal_size("Archived and active journals take up 18.0M in the file system.")
        18874368
        >>> parse_journal_size("Archived and active journals take up 0B in the file system.")
        0
        >>> parse_journal_size("Archived and active journals take up 1.5G in the file system.")
        1610612736
        >>> parse_journal_size("unrelated garbage") is None
        True

    See Also:
        [`get_journal_disk_usage`][]: Runs journalctl and parses its output with this function.
    """
    match = _JOURNAL_SIZE_RE.search(output)
    if not match:
        logger.debug(f"Could not parse journal size from output: {output!r}")
        return None

    value, unit = match.groups()
    return int(float(value) * _SIZE_UNITS[unit])


def get_journal_disk_usage() -> int | None:
    """
    Measure the current journal disk usage in bytes.

    Runs the unprivileged `journalctl --disk-usage` command and parses its output. Returns `None`
    if the command fails or its output does not parse.

    Returns:
        (int | None): Total journal size in bytes, or `None` when unavailable.

    See Also:
        [`parse_journal_size`][]: Pure parser used for the command output.
    """
    logger.debug("Querying journal disk usage")
    result = run_command(["journalctl", "--disk-usage"])

    if not result.success:
        logger.warning(f"Failed to query journal disk usage: {result.stderr}")
        return None

    return parse_journal_size(result.stdout)


def is_journal_persistent(journal_dir: Path = JOURNAL_DIR) -> bool:
    """
    Check whether the system uses a persistent journal directory.

    This function is useful for determining if the journal is configured to persist across reboots
    or if it is volatile (e.g., stored in memory). The existence of the journal directory
    indicates that it is persistent.

    Args:
        journal_dir (Path): Journal storage directory to inspect. Defaults to `/var/log/journal`.

    Returns:
        bool: `True` if `journal_dir` exists as a directory, `False` otherwise.
    """
    return journal_dir.is_dir()


def vacuum_journal(days: int, *, rotate: bool = True) -> CommandResult:
    """
    Rotate and vacuum archived systemd journal files via sudo.

    Builds `journalctl [--rotate] --vacuum-time=<days>d` and runs it with elevated privileges
    using a 300-second timeout.

    Args:
        days (int): Retain journal entries from the last `days` days.
        rotate (bool): If `True` (default), pass `--rotate` before vacuuming.

    Returns:
        CommandResult: Structured result of the privileged `journalctl` execution.

    See Also:
        [`run_command_with_sudo`][archcare.utils.system.run_command_with_sudo]: Sudo execution
            wrapper used for the mutation.
    """
    command = [
        "journalctl",
        *(["--rotate"] if rotate else []),
        f"--vacuum-time={days}d",
    ]
    logger.debug(f"Vacuuming journal: {' '.join(command)}")
    return run_command_with_sudo(command, options=CommandOptions(timeout=300))
