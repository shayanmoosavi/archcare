# AGENTS.md - Archcare Project Reference

This document provides a comprehensive reference for working with the Archcare codebase. It covers architecture, key patterns, and practical guidance for common tasks.

> **Global instructions**: see `~/.agents/AGENTS.md` for cross-project agent instructions (communication protocol, exploration policy, quality gates). Where the two conflict, this project file takes precedence.

---

## Project Overview

**Archcare** is a system maintenance CLI for Arch Linux that:

- Checks for failed systemd services (`failed-services`)
- Runs health checks (disk, memory, CPU, filesystem, pacman database) (`health-check`)
- Refreshes mirrorlist via `reflector` with backup/rollback (`mirrorlist-update`)
- Tracks maintenance task schedules and reports what's due (`maintenance-check`)
- Rotates and vacuums the systemd journal with a disk-usage gate (`journal-cleanup`)
- Runs full-system updates (`system-update`) with recovery via `recovery_service` (`task recover`)

**Tech Stack**: Python 3.13–3.14 (`requires-python = ">=3.13,<3.15.0"`), Typer (CLI), Rich (terminal UI), Loguru (logging), Pydantic (config/validation), psutil (system metrics)

---

## Architecture (Layered)

```
cli/        → Typer commands, presenters, terminal rendering
services/   → Business logic, orchestrates core + config for each command
tasks/      → Task implementations inheriting from BaseTask
core/       → Task execution, scheduling, task/formatter registry
config/     → Pydantic models, TOML/JSON loading and persistence
utils/      → subprocess wrappers, system/hardware queries, notifications
```

### Key Architectural Principles

1. **Dependency Injection** - `AppContext` builds a `TaskExecutor` once per invocation and threads it down through `ctx.obj`; nothing reaches for global state.

2. **Ports for Environment-Specific Code** - `TaskInteraction` (confirm/notify), `TaskProgress` (progress display), and `TaskDetailFormatter` (render task details) are duck-typed protocols defined in `core/`, with CLI implementations in `cli/` injected via the `TaskDependencies` bundle (`deps=` constructor argument; data travels as arguments, collaborators in the bundle). This enables a future GUI to reuse `core/` and `config/` unmodified. See `docs/architecture/registry-and-ports.md`.

3. **Static Registry** - `TaskRegistry` (`core/task_registry.py`) maps each task name to its execution class and detail formatter class.

4. **Typed Task Results** - `TaskResult[TDetails]` is generic over a per-task details dataclass (`FailedServicesDetails`, `HealthCheckDetails`, etc. in `core/task_details.py`).

5. **Exception Hierarchy** - Every layer has its own domain exceptions rooted in `ArchcareError` (`archcare/exceptions.py`), with `core`/`config` exceptions that pass through Pydantic validators deliberately also subclassing `ValueError`.

---

## Directory Structure (Key Files)

### Core Layer (`src/archcare/core/`)

| File               | Purpose                                                                                                                                                                          |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `base_task.py`     | `BaseTask` - abstract base with `execute()`, `pre_check()`, `should_run()`, `post_execute()`, `rollback()`, `run()`                                                              |
| `dependencies.py`  | `TaskDependencies` - frozen dataclass bundle of optional collaborators (`interaction`, `progress`, `notification_manager`)                                                       |
| `executor.py`      | `TaskExecutor` - coordinates task instantiation, execution, state updates; derives task-facing `TaskDependencies` bundles in `_create_task()`                                    |
| `task_registry.py` | `TaskRegistry`, `TaskDescriptor` - static mapping of task name → (class, formatter)                                                                                              |
| `models.py`        | `TaskResult[TDetails]`, `TaskStep`, `IssueSeverity`, `MaintenanceIssue`, factory functions (`success`, `failed`, `skipped`, `partial`)                                           |
| `task_details.py`  | Per-task detail dataclasses: `FailedServicesDetails`, `HealthCheckDetails`, `MaintenanceCheckDetails`, `MirrorlistUpdateDetails`, `SystemUpdateDetails`, `JournalCleanupDetails` |
| `scheduler.py`     | `TaskScheduler` - determines if tasks are due based on frequency/last run                                                                                                        |
| `formatter.py`     | `TaskDetailFormatter` protocol, `DefaultFormatter`                                                                                                                               |
| `interaction.py`   | `TaskInteraction` protocol, `NonInteractive` implementation                                                                                                                      |
| `progress.py`      | `TaskProgress` protocol (`start()`, `advance()`, `stop()`, `pause()`, `spinner()`), `NoOpProgress`                                                                               |
| `notifications.py` | `NotificationManager` - desktop notifications via `notify-send`                                                                                                                  |
| `exceptions.py`    | Core exception hierarchy                                                                                                                                                         |

### Config Layer (`src/archcare/config/`)

| File            | Purpose                                                                                                                                                                                                                                  |
| --------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `models.py`     | Pydantic models: `TaskConfig`, `TasksConfig`, `AppSettings`, `AppState`, `TaskState`, `MirrorlistSettings`, `MaintenanceCheckSettings`, `HealthCheckSettings`, `SystemUpdateSettings`, `JournalCleanupSettings`, `IgnoredServicesConfig` |
| `enums.py`      | Enums: `TaskType`, `TaskStatus`, `SkipReason`, `LogLevel`                                                                                                                                                                                |
| `loader.py`     | `ConfigLoader` - loads/saves TOML (settings, tasks, ignored-services) and JSON (state)                                                                                                                                                   |
| `exceptions.py` | Config-layer exceptions rooted at `ArchcareConfigError` (`UnknownTaskError`, `HomeDirectoryResolutionError`, `InvalidUnitNameError`, ...) — several deliberately also subclass `ValueError`                                              |
| `defaults.py`   | Default TOML document builders for initial config creation                                                                                                                                                                               |
| `logging.py`    | Logging setup with loguru                                                                                                                                                                                                                |
| `user.py`       | `UserContext` - resolves ARCHCARE_USER/SUDO_USER, chown helpers                                                                                                                                                                          |

### Tasks Layer (`src/archcare/tasks/`)

| File                   | Purpose                                                                                |
| ---------------------- | -------------------------------------------------------------------------------------- |
| `failed_services.py`   | `FailedServicesTask` - checks systemd failed units                                     |
| `health_check.py`      | `HealthCheckTask` - disk, memory, CPU, filesystem, pacman checks                       |
| `mirrorlist_update.py` | `MirrorlistUpdateTask` - runs reflector with backup/rollback                           |
| `maintenance_check.py` | `MaintenanceCheckTask` - scheduler-aware "what's due" report                           |
| `journal_cleanup.py`   | `JournalCleanupTask` - rotates and vacuums the systemd journal with a disk-usage gate  |
| `system_update.py`     | `SystemUpdateTask` - full pacman + AUR upgrade with pre-checks, rollback, and recovery |

### Services Layer (`src/archcare/services/`)

| File                  | Purpose                                                                                                                                             |
| --------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `task_service.py`     | `TaskService` - high-level operations: `run_task`, `get_task_status`, `list_tasks`                                                                  |
| `setup_service.py`    | `ConfigService` - config creation; `TimerService` - systemd timer installation                                                                      |
| `debug_service.py`    | `DebugService` - notification testing                                                                                                               |
| `recovery_service.py` | `RecoveryService` - reads recovery records, builds executable recovery commands (`snapper rollback`, `bash downgrade.sh`, `pacman -S`)              |
| `responses.py`        | Response dataclasses for service layer (includes `RecoveryResponse`)                                                                                |
| `exceptions.py`       | `ArchcareServiceError` base + service-layer exceptions (`TaskNotFoundError`, `ConfigNotInitializedError`, `NotRootError`, notification errors, ...) |

### CLI Layer (`src/archcare/cli/`)

| File             | Purpose                                                                                                                                             |
| ---------------- | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `app.py`         | Typer app, command groups, main callback                                                                                                            |
| `context.py`     | `AppContext` - per-invocation context with lazy `ConfigLoader`, `TaskExecutor`, `TaskRegistry`                                                      |
| `commands/`      | Command implementations: `task.py`, `setup.py`, `logs.py`, `debug.py`                                                                               |
| `presenters/`    | Terminal rendering: `task_presenter.py`, `maintenance_presenter.py`, `setup_presenter.py`, `debug_presenter.py`, task formatters in `formatters.py` |
| `interaction.py` | `CliInteraction` - implements `TaskInteraction` for CLI                                                                                             |
| `progress.py`    | `RichProgress` - implements `TaskProgress` with Rich                                                                                                |

### Utils Layer (`src/archcare/utils/`)

| File               | Purpose                                                                                                                                                          |
| ------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `hardware.py`      | Disk, memory, CPU queries via psutil                                                                                                                             |
| `pacman.py`        | Pacman database/package health checks                                                                                                                            |
| `mirrorlist.py`    | Mirrorlist parsing, reflector invocation                                                                                                                         |
| `info_models.py`   | Frozen dataclasses returned by utils queries: `ServiceStatusInfo`, `DiskUsageInfo`, `MemoryInfo`, `CpuInfo`, `MirrorlistInfo`                                    |
| `output.py`        | Global Rich `Console` + print helpers (`print_success`, `print_error`, `print_panel`, `print_table`); `configure_console()` mutes output in non-interactive runs |
| `system.py`        | `run_command`, `run_command_with_sudo` - subprocess wrappers (the ONLY OS boundary); `CommandOptions` - dataclass for command options                            |
| `journal.py`       | systemd journal disk-usage measurement, persistence detection, and privileged rotate/vacuum helpers                                                              |
| `system_update.py` | AUR upgrades, Arch news checks, kernel reboot detection, Btrfs snapshot helpers for `system-update` task                                                         |

---

## Key Patterns

### Adding a New Task

1. **Create detail dataclass** in `core/task_details.py`:

```python
@dataclass(frozen=True)
class MyTaskDetails:
    field1: str
    field2: int = 0
```

2. **Create task class** in `tasks/my_task.py` inheriting `BaseTask`:

```python
from archcare.core.base_task import BaseTask
from archcare.core.models import TaskResult, success


class MyTask(BaseTask):
    def pre_check(self) -> tuple[bool, str]:
        # Verify prerequisites (e.g., command exists)
        return True, ""

    def should_run(self) -> tuple[bool, str, SkipReason | None]:
        # Runtime decision - is there work to do?
        return True, "", None

    def execute(self) -> TaskResult[MyTaskDetails]:
        # Main logic
        return success("Done", details=MyTaskDetails(field1="value"))

    def post_execute(self, result: TaskResult) -> None:
        # Cleanup, notifications
        pass
```

3. **Create formatter** in `cli/presenters/` implementing `TaskDetailFormatter` protocol.

4. **Register in `cli/context.py`** `DEFAULT_TASK_REGISTRY`:

```python
(TaskDescriptor("my-task", MyTask, MyTaskFormatter),)
```

5. **Add default config** in `config/defaults.py` `build_tasks_toml()`.

### Task Execution Flow

```
User runs: archcare task run failed-services
                │
                ▼
Typer callback → AppContext (builds executor, registry, loader)
                │
                ▼
TaskService.run_task() → TaskExecutor.execute_task()
                │
                ▼
TaskExecutor._create_task() → FailedServicesTask(config, settings, ...)
                │
                ▼
BaseTask.run() → pre_check() → should_run() → execute() → post_execute()
                │
                ▼
TaskExecutor._update_state() → saves next_due to state.json
                │
                ▼
TaskPresenter.render_run() → terminal output
```

### Configuration Files

| File                    | Location                   | Purpose                                                               |
| ----------------------- | -------------------------- | --------------------------------------------------------------------- |
| `tasks.toml`            | `~/.config/archcare/`      | Task definitions: name, type, frequency, enabled, description         |
| `settings.toml`         | `~/.config/archcare/`      | Global + per-task settings (log level, mirrorlist params, thresholds) |
| `ignored-services.toml` | `~/.config/archcare/`      | List of systemd units to exclude from failed-services                 |
| `state.json`            | `~/.local/state/archcare/` | Last run timestamps, next due dates, status per task                  |

### State Management

- `AppState` holds `TaskState` per task: `last_run`, `last_status`, `next_due`, `run_count`, `last_error`, `skip_reason`
- `TaskExecutor._update_state()` called after every execution (success, failure, skip)
- Next due calculated: `datetime.now() + timedelta(days=frequency)` on success; preserved on skip/failure

---

## Testing

### Structure

```
tests/
├── unit/           # Mirrors src/archcare/ 1:1, mocks at precise boundaries
│   ├── cli/
│   │   ├── commands/
│   │   └── presenters/
│   ├── config/
│   ├── core/
│   ├── services/
│   ├── tasks/
│   ├── utils/
│   └── conftest.py
└── integration/    # Real CLI via CliRunner, real AppContext, real file I/O (tmp_path)
    ├── cli/
    ├──tasks/
    └── conftest.py
```

### Test Principles

- **Unit tests**: Real Pydantic models over bare mocks; `mocker.patch.object` over stacked `@patch`; specced mocks (`MagicMock(spec=X)`)
- **Integration tests**: Only mock `utils/system.py`'s `run_command`/`run_command_with_sudo` and desktop notifications
- Run: `uv run pytest`, `uv run pytest tests/unit`, `uv run pytest tests/integration`

### Pytest Config

- `import-mode=importlib` (avoids `sys.path` manipulation)
- Coverage via `pytest-cov`
- Mocking via `pytest-mock`

---

## Development Commands

```bash
# Install deps (all groups)
uv sync --all-groups

# Run tests
uv run pytest                    # full suite
uv run pytest tests/unit         # unit only
uv run pytest tests/integration  # integration only

# Type checking
uv run ty check

# Linting
uv run ruff check
uv run ruff format

# CI order (must pass in this sequence)
uv run ruff check && uv run ruff format --check && uv run pytest && uv run ty check

# Build (standalone binary via nuitka)
uv sync --group build
uv run scripts/build.sh

# Docs (CI runs this too: regenerate API stubs, then strict build)
uv run python scripts/gen_api_docs.py
uv run zensical build --strict

# Commit conventions (commitizen)
uv run cz commit
```

### Dependency Groups

- `dev`: ruff, ty, prek, commitizen, docs, test
- `build`: nuitka, patchelf
- `docs`: mkdocstrings-python, mkdocs-material[imaging], mkdocs-literate-nav, griffelib, mkdocs-git-revision-date-localized-plugin, zensical
- `test`: pytest, pytest-cov, pytest-mock

---

## Just task runner (local dev workflow only)

`just` (no args) runs the first recipe (`sync`). `just --list` shows all recipes. Install: `sudo pacman -S just` or `cargo install just`.

Key recipes (mirroring CI commands):

```bash
# Sync all dependency groups
just sync

# Lint + format check (same order as CI)
just lint

# Static type check
just type-check

# Run full CI gate: lint -> tests -> type check
just check

# Run test suite
just test

# Run unit / integration tests only
just test-unit  # or: just test-integration

# Run doctests
just doctest
```

`just` recipes wrap `uv` commands; no venv activation needed. The `build` and `commit` recipes map to `uv sync --group build && scripts/build.sh` and `cz commit` respectively. `just clean` and `just clean-cache` remove build artifacts and caches.

---

## Documentation (Zensical)

### Site Structure (4 sections, 14 hand-written pages + generated API stubs)

| Section       | Pages                                                                                                          |
| ------------- | -------------------------------------------------------------------------------------------------------------- |
| Home          | `docs/index.md` - hero + "Where to go next" cards to the 3 sections                                            |
| Architecture  | `architecture/{index,class-relationships,task-lifecycle,registry-and-ports,configuration,adr}.md`              |
| Guides        | `guides/{index,getting-started,adding-a-task,contributing}.md`                                                 |
| Reference     | `reference/{index,cli,configuration-files}.md`                                                                 |
| Reference API | `reference/api/**` - auto-generated mkdocstrings stubs (gitignored; regenerate with `scripts/gen_api_docs.py`) |

### Config Essentials (`mkdocs.yml`)

- Zensical theme (`variant: modern`), nav tabs, section hubs with card grids
- API reference via `mkdocstrings` `:::` autodoc stubs generated by `scripts/gen_api_docs.py` (Griffe); nav resolved by `mkdocs-literate-nav` (`navigation.indexes` collapses each API package section into its index page)
- `git-revision-date-localized` (creation dates)

### Commands

```bash
uv run zensical build --strict     # Verify: must exit 0 with zero build warnings
uv run zensical serve              # Live-reload preview
uv run ruff format --check docs/  # Format check covers python code blocks in docs/ as well
```

**Rule**: the strict build must stay green. `WARNING:root:` lines from
`git-revision-date-localized` are git-history notices for uncommitted files — they disappear
after commit; strict mode ignores them.

---

## Common Tasks Reference

### Run a task manually

```bash
archcare task run failed-services --force --verbose
```

### Check what's due

```bash
archcare task status --due
```

### List all tasks

```bash
archcare task list --type automated
```

### First-time setup

```bash
archcare setup config      # Creates config files
archcare setup timers      # Installs systemd timers (needs sudo)
```

### Debug notifications

```bash
archcare debug test-notification --severity warning
```

---

## Design Notes (`system-update` feature)

- **Executable-command contract**: `RecoveryService.get_recovery_info()` returns executable commands (`snapper rollback <id>`, `bash downgrade.sh`, `pacman -S -`) — not comments or stubs. The CLI presenter (`TaskPresenter.render_recovery()`) renders them with `rich.markup.escape()` to prevent `MarkupError` from package names with brackets (`[linux]-...`).
- **Full-state restore mechanism**: Before any upgrade, the `system-update` task saves `snapper` snapshot info (if available) and the sync DB. The restore script (`downgrade.sh`) pipes `pacman -Qe` (explicitly installed packages) to `pacman -S -`; `pacman -Qmq` lists foreign/AUR packages for manual reinstalation. This matches the ArchWiki `pacman -S` dependency-resolution method (`pacman/Installation` page).
- **Durable recovery artifacts**: The `downgrade.sh` script is written once (guarded by `exists()`) and never regenerated. `cache_keep_uninstalled_versions = 1` (default raised from 0) preserves uninstalled package artifacts for recovery.
- **Task result typed**: `SystemUpdateDetails` (frozen dataclass) carries `repo_updates_count`, `aur_updates_count`, `packages_upgraded`, `aur_packages_upgraded`, `aur_packages_failed`, `packages_removed`, `pacnew_files`, `pre_update_snapshot_id`, and `cache_freed_bytes`. Registered in `cli/context.py` `DEFAULT_TASK_REGISTRY`.
- **Prompt-capable launches must never meet a live progress render** (bar _or_ spinner —
  `RichProgress.spinner()` runs its own live-rendered widget, so a spinner is _not_ inherently
  safer than the bar). Every launch that can open a prompt — sudo traffic (including the
  `sudo -v` credential refresh) and `paru -Sua` (future tools via `_PROMPT_CAPABLE_TOOLS`) —
  must run with the display not live: before any display has started, or inside
  `self.progress.pause()` (`system-update`: backup/pacman/paru/snapper/paccache and the
  rollback restore; `health-check`: `pacman -Qk`). Sudo may instead ride a pre-warmed
  credential cache from an earlier unpaused `sudo -v`: mirrorlist-update runs
  `ensure_sudo_credentials()` _first_ in `execute()`
  (a declined prompt aborts before any file exists, so `rollback()` must never find a backup to
  "restore"), keeping the reflector spinner deliberately for its nondeterministic network phase
  (covered by the pre-warm), and `journal-cleanup` likewise runs `ensure_sudo_credentials()`
  _first_ in `execute()` and never starts a display at all (no progress bar, spinner, or pause
  bracket), so a declined prompt aborts before the irreversible vacuum; a fresh timestamp never
  exempts a non-sudo prompt such as `paru`'s diff review. Root-owned retention backups are deleted via `delete_backups()`
  (`sudo rm -f`); a plain `unlink()` raises PermissionError.
    - Enforcement is behavioral — source-level checks (grep/AST of the task file) cannot see the
      wrapper, which is referenced only inside the utils modules. The shared `prompt_guard_ledger`
      fixture (`tests/unit/tasks/conftest.py`) patches the single launch seam `utils.system._launch`
      (an alias of the source tree's only `subprocess.run`, which both wrappers funnel into even
      via from-imported copies), pins `utils.system.is_root` to `False` so a root runner cannot
      drop the `sudo` prefix past the router, and raises `AssertionError` at the exact offending
      launch — an unwired guard, a live cold sudo call, or a live `paru -Sua` — with liveness read
      from the task's own `RichProgress.is_live`, injected through `TaskDependencies(progress=...)`
      the way `TaskExecutor._create_task()` delivers ports (guard tests never assign `task.progress`
      directly). Every violation message is recorded in `ledger.violations` and re-asserted in each
      guard class's `task_deps` teardown — `post_execute()`/`rollback()` deliberately swallow
      `Exception`, and that teardown also stops the bound render (direct-`execute()` tests never
      reach `run()`'s `finally`). If anything bypasses the seam the recording goes vacuous, which
      each task's anti-vacuous `first_tokens()` assertion flags loudly.

---

## Environment Variables

| Variable        | Purpose                                                      |
| --------------- | ------------------------------------------------------------ |
| `ARCHCARE_USER` | Override target user (for systemd timers running as root)    |
| `SUDO_USER`     | Original user when running via sudo (used by `setup timers`) |

---

## Error Handling Patterns

- **Config errors**: `ConfigNotInitializedError` → CLI catches, suggests `archcare setup config`
- **Task not found**: `TaskNotRegisteredError` (core) / `TaskNotFoundError` (services)
- **CLI `task run` failures**: logged via Loguru before exiting 1, so errors reach `archcare.log` and — in non-interactive/systemd runs — stderr/journald through the `ERROR`+ handler in `setup_logging()`
- **Validation errors**: Pydantic `ValidationError` caught in `ConfigLoader`, falls back to defaults
- **OS errors**: Wrapped in `utils/system.py` → `CommandResult` with stdout/stderr/exit_code

---

## Ports (Protocols for Extensibility)

| Protocol              | Location              | CLI Implementation                  | Purpose                                        |
| --------------------- | --------------------- | ----------------------------------- | ---------------------------------------------- |
| `TaskInteraction`     | `core/interaction.py` | `cli/interaction.py:CliInteraction` | confirm(), notify()                            |
| `TaskDetailFormatter` | `core/formatter.py`   | `cli/presenters/*.py`               | format() -> list[str]                          |
| `TaskProgress`        | `core/progress.py`    | `cli/progress.py:RichProgress`      | start(), advance(), stop(), pause(), spinner() |

A GUI frontend would implement the `TaskInteraction` and `TaskProgress` protocols, wrap them in one `TaskDependencies` bundle, and pass it to `TaskExecutor` via `deps=` (see `docs/architecture/registry-and-ports.md`).

---

## Important Notes for Contributors

1. **Layering**: `core/` and `config/` must NEVER import from `cli/` or `services/`
2. **Single registry**: All task registration happens in `cli/context.py` `DEFAULT_TASK_REGISTRY`
3. **State file ownership**: When running as root via systemd, `TaskExecutor._update_state()` chowns state file to target user
4. **Logging**: Per-task log handlers added/removed in `BaseTask.run()` via `setup_task_logging()`
5. **Notifications**: `NotificationManager` lazily constructed (does `notify-send` availability check on init)
6. **Keep this file in sync**: If you discover this file disagrees with the codebase, invoke the agents-md-sync skill before finishing.
