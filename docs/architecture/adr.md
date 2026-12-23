# Architecture Decision Record

**Applies to:** Archcare 0.8.x
**Recorded:** 2026-11-02
**Status:** Accepted — every decision below reflects implemented behavior.

This page is the durable, reviewable copy of Archcare's architecture decisions. The same document
is stored in the project's codebase-memory graph (through `manage_adr`), so agents can recall it
without reading the repository; this file is what humans review and what git preserves.

Related pages: [Registry, ports & extensibility](registry-and-ports.md),
[Task execution lifecycle](task-lifecycle.md), [Configuration & state](configuration.md),
[Class relationships](class-relationships.md).

## Purpose and scope

This document captures the architectural decisions that are expensive to reverse and easy to
violate by accident. It is written for both humans and agents working in the repository.

- Each entry follows **Context → Decision → Consequences**, with **Evidence** paths for
  verification.
- Decisions describe the codebase as it is, not aspirations. Unimplemented work is listed under
  _Known limitations_ rather than as a decision.
- When behavior changes, update the relevant entry — do not append a contradictory one.

## System context

Archcare is a maintenance CLI for Arch Linux. It runs discrete maintenance tasks either
interactively or from systemd timers:

| Task                | Responsibility                                                             |
| ------------------- | -------------------------------------------------------------------------- |
| `failed-services`   | Report failed systemd units (with an ignore list)                          |
| `health-check`      | Disk, memory, CPU, filesystem, and pacman database checks                  |
| `journal-cleanup`   | Rotate and vacuum the systemd journal with a disk-usage gate               |
| `mirrorlist-update` | Regenerate the mirrorlist with `reflector`, with backup/rollback           |
| `maintenance-check` | Report which tasks are due or overdue                                      |
| `system-update`     | Full pacman + AUR upgrade with snapshots, rollback, and recovery artifacts |

Runtime: Python `>=3.13,<3.15` (uses PEP 695 generics), Typer for the CLI, Rich for terminal
rendering, Loguru for logging, Pydantic for models and validation, psutil for hardware queries,
tomlkit for comment-preserving TOML writes.

## Decision index

| ID      | Decision                                                                        | Status   |
| ------- | ------------------------------------------------------------------------------- | -------- |
| ADR-001 | One-way layered architecture; `core`/`config` never import `cli`/`services`     | Accepted |
| ADR-002 | `AppContext` is the single composition root, injected via `ctx.obj`             | Accepted |
| ADR-003 | Environment-specific behavior sits behind ports in `core`, implemented in `cli` | Accepted |
| ADR-004 | One static task registry is the only registration point                         | Accepted |
| ADR-005 | `BaseTask.run()` is a template method over five overridable hooks               | Accepted |
| ADR-006 | Task results and details are typed, immutable, and generic                      | Accepted |
| ADR-007 | Each layer has its own exception hierarchy under `ArchcareError`                | Accepted |
| ADR-008 | TOML for configuration, JSON for state, one loader as the only gateway          | Accepted |
| ADR-009 | All process execution is confined to `utils/system.py`                          | Accepted |
| ADR-010 | Scheduling is due-date based, and state advances only on real progress          | Accepted |
| ADR-011 | No prompt-capable command may run while a live render is on screen              | Accepted |
| ADR-012 | Recovery instructions are executable commands, with durable artifacts           | Accepted |
| ADR-013 | Unit tests mirror the source tree; integration tests mock only the OS boundary  | Accepted |

---

## ADR-001 — One-way layered architecture

### Context

The CLI, the task implementations, and the domain rules change at different rates. Letting a
domain module import terminal rendering couples business rules to Rich and makes the system
untestable without a terminal.

### Decision

Dependencies point inward and never outward:

```text
cli/        presentation + argument parsing + rendering
services/   command-level orchestration and response objects
tasks/      concrete maintenance tasks
core/       task lifecycle, executor, registry, models, ports
config/     Pydantic models, loading/persistence, logging, user context
utils/      leaf infrastructure: subprocess, hardware, pacman, mirrorlist, output
```

Rules:

- `core/` and `config/` **must never** import from `cli/` or `services/`.
- `utils/` is the leaf layer: it imports nothing from `archcare` and may be used by any layer.
- `config/` may use `utils/` (for ownership and unit-name validation) but not `core/`.
- Terminal rendering lives only in `cli/presenters/` and `cli/progress.py`.

### Consequences

- `core/` and `config/` can be reused by a future GUI unchanged.
- Formatting must be expressed either as a port implementation (ADR-003) or as typed detail
  data (ADR-006); printing from a task is a layering violation.
- The import rule is mechanically checkable and should stay in review checklists.

### Evidence

[`archcare.core`][] and [`archcare.config`][] contain no imports from [`archcare.cli`][] or
[`archcare.services`][]; [`archcare.utils`][] has no intra-project imports.

---

## ADR-002 — `AppContext` is the single composition root

### Context

Wiring a loader, executor, registry, interaction, and progress renderer per command at module
scope would create globals and make tests depend on process state.

### Decision

[`AppContext`][archcare.cli.context.AppContext] is constructed once per CLI invocation and
threaded through Typer's `ctx.obj`. It lazily builds:

- [`ConfigLoader`][archcare.config.loader.ConfigLoader] (paths derived from settings/XDG),
- [`TaskRegistry`][archcare.core.task_registry.TaskRegistry] from `DEFAULT_TASK_REGISTRY`,
- [`TaskExecutor`][archcare.core.executor.TaskExecutor], receiving the loader, registry,
  [`CliInteraction`][archcare.cli.interaction.CliInteraction],
  [`RichProgress`][archcare.cli.progress.RichProgress], and notification manager.

Commands receive context objects as arguments; they do not construct collaborators themselves.

### Consequences

- Tests can build a real `AppContext` with `tmp_path`-based paths and no monkey-patching.
- Lazy construction keeps fast commands (for example `--help`) from reading config files.
- Adding a collaborator means extending the context, not introducing a module-level singleton.

### Evidence

[`archcare.cli.context`][], [`archcare.cli.app`][], [`archcare.cli.commands`][].

---

## ADR-003 — Ports and adapters for environment-specific behavior

### Context

Tasks need to ask questions, show progress, and render results. Doing that directly would bind
them to Rich and to an interactive terminal, and would make headless (systemd) execution
untestable.

### Decision

Three duck-typed protocols are defined in `core/`:

| Port                  | Location              | Methods                                        | CLI adapter                    | Headless default   |
| --------------------- | --------------------- | ---------------------------------------------- | ------------------------------ | ------------------ |
| `TaskInteraction`     | `core/interaction.py` | `notify`, `confirm`                            | `CliInteraction`               | `NonInteractive`   |
| `TaskProgress`        | `core/progress.py`    | `start`, `advance`, `stop`, `pause`, `spinner` | `RichProgress`                 | `NoOpProgress`     |
| `TaskDetailFormatter` | `core/formatter.py`   | `format(details) -> list[str]`                 | `cli/presenters/formatters.py` | `DefaultFormatter` |

Collaborators travel as a single frozen `TaskDependencies` bundle (`interaction`, `progress`,
`notification_manager`). `TaskExecutor._create_task()` derives that bundle for every task; the
formatter is selected from the registry descriptor.

### Consequences

- A GUI implements the same three protocols and passes one `TaskDependencies` bundle.
- `pause()` and `spinner()` are part of the port contract, not a Rich detail — the headless
  implementation must make them honest no-ops (ADR-011).
- Tests inject ports through the bundle; assigning `task.progress` after construction is not
  representative of production wiring.

### Evidence

[`TaskDependencies`][archcare.core.dependencies.TaskDependencies],
[`TaskInteraction`][archcare.core.interaction.TaskInteraction],
[`TaskProgress`][archcare.core.progress.TaskProgress],
[`TaskDetailFormatter`][archcare.core.formatter.TaskDetailFormatter],
[`TaskExecutor`][archcare.core.executor.TaskExecutor].

---

## ADR-004 — One static task registry

### Context

Tasks could be discovered via entry points, decorators, or filesystem scanning. All three make
execution non-deterministic and hide the full task surface from readers.

### Decision

[`archcare.cli.context`][archcare.cli.context] holds `DEFAULT_TASK_REGISTRY`, a tuple of
[`TaskDescriptor`][archcare.core.task_registry.TaskDescriptor]
(`name`, `task_class`, `formatter_class`):

```text
failed-services, health-check, journal-cleanup, mirrorlist-update, maintenance-check, system-update
```

[`TaskRegistry`][archcare.core.task_registry.TaskRegistry] answers `get_task_class`,
`get_formatter_class`, and `names`, and raises
[`TaskNotRegisteredError`][archcare.core.exceptions.TaskNotRegisteredError] (listing valid names)
for unknown tasks. The registry is the only mapping between task names and implementations.

### Consequences

- Adding a task is an explicit five-part change: detail dataclass, task class, formatter,
  registry descriptor, and default config entry — see
  [Adding a task](../guides/adding-a-task.md).
- No third-party task can be added without editing the project — intentional.
- Task names are stable identifiers used by config, state, logs, and systemd timers.

### Evidence

[`archcare.core.task_registry`][], [`archcare.cli.context`][].

---

## ADR-005 — `BaseTask.run()` is a template method

### Context

Every task needs the same guard rails: prerequisite checks, a due/deferred decision, timing,
per-task logging, cleanup, and failure recovery. Duplicating that per task would drift.

### Decision

Subclasses implement hooks; [`BaseTask.run()`][archcare.core.base_task.BaseTask.run] owns the
sequence:

1. `set_start_time()`
2. attach a per-task rotating log handler
3. `pre_check()` → on failure return `skipped(..., SkipReason.DEPENDENCY_FAILED)`
4. `should_run()` → on refusal return `skipped(reason, skip_reason)`
5. `execute()` → `TaskResult`
6. `post_execute(result)` for notifications/cleanup
7. on **unhandled exception** only: `rollback()`
8. `finally`: remove the log handler and stop progress
9. `create_result()` stamps `duration_seconds`

A task returning `failed(...)` does **not** trigger `rollback()`; rollback is reserved for
exceptions that leave partial state behind.

### Consequences

- `rollback()` must be safe to call when nothing was mutated, and must not raise (the runner
  logs rollback failures as critical and continues).
- `pre_check()`/`should_run()` must be cheap and side-effect free; they are not the place to
  acquire resources.
- Progress is always stopped, including for skipped and failed runs.

### Evidence

[`BaseTask`][archcare.core.base_task.BaseTask] (`run`, `pre_check`, `should_run`, `execute`,
`post_execute`, `rollback`, `create_result`).

---

## ADR-006 — Typed, immutable, generic task results

### Context

Returning dictionaries for results and getting tasks to print their own summaries produced
inconsistent output and made presenters depend on task internals.

### Decision

- [`TaskResult[TDetails]`][archcare.core.models.TaskResult] is a generic (PEP 695) result with
  `status`, `message`, `details`, `error`, `timestamp`, `duration_seconds`, and `skip_reason`.
- Factory functions `success`, `failed`, `skipped`, and `partial` are the only constructors in
  practice.
- Per-task detail dataclasses are frozen and live in `core/task_details.py`:
  [`FailedServicesDetails`][archcare.core.task_details.FailedServicesDetails],
  [`HealthCheckDetails`][archcare.core.task_details.HealthCheckDetails],
  [`JournalCleanupDetails`][archcare.core.task_details.JournalCleanupDetails],
  [`MaintenanceCheckDetails`][archcare.core.task_details.MaintenanceCheckDetails],
  [`MirrorlistUpdateDetails`][archcare.core.task_details.MirrorlistUpdateDetails],
  [`SystemUpdateDetails`][archcare.core.task_details.SystemUpdateDetails].
- [`TaskStep`][archcare.core.models.TaskStep], [`IssueSeverity`][archcare.core.models.IssueSeverity],
  and [`MaintenanceIssue`][archcare.core.models.MaintenanceIssue] model progress and findings.

### Consequences

- Presenters format typed details; tasks never print.
- Adding a detail field is a schema change visible to every formatter.
- `TaskResult` is shared by core, services, and CLI — it is the boundary value object.

### Evidence

[`archcare.core.models`][], [`archcare.core.task_details`][], [`archcare.cli.presenters.formatters`][].

---

## ADR-007 — Per-layer exception hierarchies

### Context

A single exception type forces callers to string-match messages, while raw built-in exceptions
leak implementation details (Pydantic internals, subprocess errors) into the CLI.

### Decision

- Root: [`ArchcareError`][archcare.exceptions.ArchcareError].
- Per-layer bases: [`ArchcareCoreError`][archcare.core.exceptions.ArchcareCoreError],
  [`ArchcareConfigError`][archcare.config.exceptions.ArchcareConfigError],
  [`ArchcareServiceError`][archcare.services.exceptions.ArchcareServiceError].
- Exceptions that can surface inside a Pydantic validator deliberately **also** subclass
  `ValueError` — for example `UnknownTaskError`, `HomeDirectoryResolutionError`, and
  `InvalidUnitNameError`.
- Exceptions carry structured context (task name plus available names, invalid unit names)
  rather than pre-formatted prose.

### Consequences

- The CLI catches `ArchcareServiceError` at the command boundary and maps it to actionable
  output (for example `ConfigNotInitializedError` → “run `archcare setup config`”).
- `except Exception` is acceptable only in the task runner and rollback paths, where the goal is
  to log and continue.
- New errors must pick the layer base and, when validator-visible, the `ValueError` mixin.

### Evidence

[`archcare.exceptions`][], [`archcare.core.exceptions`][], [`archcare.config.exceptions`][],
[`archcare.services.exceptions`][].

---

## ADR-008 — TOML configuration, JSON state, one loader

### Context

Users hand-edit configuration and expect comments and ordering to survive. Runtime state is
machine-written and must never corrupt that configuration.

### Decision

- Configuration lives in the XDG config directory (`~/.config/archcare/`):
  `tasks.toml`, `settings.toml`, `ignored-services.toml`.
- State lives in the XDG state directory (`~/.local/state/archcare/state.json`), with the
  recovery directory as its sibling.
- [`ConfigLoader`][archcare.config.loader.ConfigLoader] is the only component that reads or
  writes these files. TOML is edited through tomlkit so comments and layout survive; state is
  JSON.
- Invalid configuration falls back to defaults instead of aborting the CLI.
- After every run, `TaskExecutor._update_state()` persists state and, when running as root via
  systemd, [`UserContext.chown_if_root()`][archcare.config.user.UserContext.chown_if_root]
  returns ownership to the target user.

### Consequences

- Paths are injectable (`ConfigLoader(config_dir=..., user=...)`), which is what makes integration
  tests real.
- No task may write config or state directly; writes go through the loader/executor.
- `ARCHCARE_USER`/`SUDO_USER` resolution determines whose files are touched under systemd.

### Evidence

[`archcare.config.loader`][], [`archcare.config.models`][], [`archcare.config.user`][],
[`TaskExecutor`][archcare.core.executor.TaskExecutor].

---

## ADR-009 — All process execution confined to `utils/system.py`

### Context

The system boundary (pacman, systemctl, reflector, paru, snapper) is where tests become slow,
flaky, and privileged. Scattering `subprocess` calls across tasks would make mocking
unmanageable.

### Decision

- [`archcare.utils.system`][] is the only module that launches processes.
- [`run_command()`][archcare.utils.system.run_command] and
  [`run_command_with_sudo()`][archcare.utils.system.run_command_with_sudo] share
  a single `_launch` seam and return a [`CommandResult`][archcare.utils.system.CommandResult]
  (`command`, `returncode`, `stdout`, `stderr`, `success`).
- Options travel in [`CommandOptions`][archcare.utils.system.CommandOptions] (`check`,
  `capture_output`, `text`, `timeout`, `cwd`, `env`); `check=False` by default so callers
  decide how to react.
- Sudo handling is centralized: `ensure_sudo_credentials()` pre-warms the timestamp,
  `is_root()` gates prefixing, and `run_command_with_sudo()` is the only sudo path.
- Higher-level OS helpers (`run_systemctl`, `check_filesystem_errors`, `get_service_status`,
  `check_command_exists`) also live here.

### Consequences

- Unit tests mock one seam (`utils.system._launch` or the wrappers) instead of many call sites.
- Tasks must not import `subprocess`.
- Interactive behavior is centralized too: `has_interactive_terminal()` decides headless mode.

### Evidence

[`archcare.utils.system`][archcare.utils.system],
[`archcare.utils`][archcare.utils] (re-exports).

---

## ADR-010 — Due-date scheduling with progress-only advancement

### Context

Maintenance tasks must be idempotent and must not “reset the clock” when they did nothing. A
skip caused by a missing dependency is not evidence that maintenance happened.

### Decision

- [`TaskScheduler`][archcare.core.scheduler.TaskScheduler] derives due-ness from each task's
  frequency plus `last_run`/`next_due` in state.
- In the executor, a not-due task is skipped with `SkipReason.NOT_DUE` under systemd; in an
  interactive run the user is offered an explicit override (`USER_CANCELLED` otherwise).
- `next_due` advances by the configured frequency **only** for successes and
  `NO_WORK_NEEDED` skips. Failures and other skips preserve the previous due date; when no
  previous due date exists (a first failed or blocked run), the executor records `now()` so
  the task stays due.
- State is updated after every attempt (success, failure, or skip), including `last_error` and
  `skip_reason`.

### Consequences

- A failed task stays due, so a timer retries it on the next tick.
- `maintenance-check` can rely on the same scheduler instead of reimplementing due logic.
- Tests must assert the persisted state, not just the returned result.

### Evidence

[`archcare.core.scheduler`][archcare.core.scheduler],
[`TaskExecutor`][archcare.core.executor.TaskExecutor]
(`_handle_due_task`, `_update_state`, `_calculate_next_due`),
[`SkipReason`][archcare.config.enums.SkipReason].

---

## ADR-011 — No live render during prompt-capable launches

### Context

Rich progress renders either a bar or a spinner as a live widget. If a command can prompt for
input (sudo password, `paru` diff review) while that widget is live, the prompt collides with
the render and the user can lose the prompt entirely. A spinner is not inherently safer than a
bar: both are live.

### Decision

Every launch that can prompt must run with the display not live, using exactly one of:

1. before any display has started,
2. inside `with self.progress.pause():`,
3. for sudo specifically, riding a credential cache pre-warmed earlier by an unpaused
   `sudo -v`.

Current application:

- `system-update` pauses around snapshot/backup, pacman, `paru -Sua`, snapper, and paccache
  operations, and around the rollback restore path.
- `health-check` pauses around `pacman -Qk`.
- `mirrorlist-update` calls `ensure_sudo_credentials()` as the first statement of `execute()`
  (a declined prompt aborts before any backup exists, so `rollback()` never “restores” a
  phantom file) and keeps the spinner for the nondeterministic network phase.
- `journal-cleanup` calls `ensure_sudo_credentials()` as the first statement of `execute()`,
  with the same pre-warm shape as `mirrorlist-update` except that it never starts a progress
  display at all — no bar, spinner, or pause bracket. A declined prompt aborts before the
  irreversible vacuum.

Enforcement is behavioral, not textual: `tests/unit/tasks/conftest.py` patches the shared
`utils.system._launch` seam, pins `is_root()` to `False`, and raises at the exact offending
launch. Violations are recorded in `ledger.violations`, re-asserted during fixture teardown,
and each task's `first_tokens()` assertion keeps the ledger from silently matching nothing.

### Consequences

- Any new prompt-capable tool must be added to the guard's set (currently
  `_PROMPT_CAPABLE_TOOLS = {("paru", "-Sua")}`) and bracketed in production code.
- A fresh sudo timestamp never exempts a non-sudo prompt such as `paru`'s diff review.
- Removing a `pause()` must fail the guard tests; if it does not, the test is supplying the
  “display dark” state from somewhere else and must be fixed rather than trusted.

### Evidence

[`TaskProgress`][archcare.core.progress.TaskProgress],
`src/archcare/tasks/{system_update,health_check,mirrorlist_update,journal_cleanup}.py`,
`tests/unit/tasks/conftest.py`, [`archcare.utils.system`][].

---

## ADR-012 — Recovery is executable commands plus durable artifacts

### Context

A failed system upgrade is the highest-stakes moment in the tool. Printing advice that the
machine cannot execute (for example `snapper rollback` on a system without snapper) wastes the
user's most valuable time.

### Decision

- Before upgrading, `system-update` records recovery information: the snapper pre-upgrade
  snapshot id (when snapper is available) and a copy of the sync database.
- Recovery artifacts live in a dedicated recovery directory:
    - `downgrade.sh` is written once and never regenerated (guarded by `exists()`); it pipes
      `pacman -Qe` output into `pacman -S -` to restore explicitly installed packages, and
      documents `pacman -Qmq` for foreign/AUR packages.
    - Uninstalled package versions are retained (`cache_keep_uninstalled_versions = 1` by default)
      so a rollback can still find them.
- [`RecoveryService.get_recovery_info()`][archcare.services.recovery_service.RecoveryService.get_recovery_info]
  returns only executable commands — `snapper rollback <id>`, `bash downgrade.sh`,
  `pacman -S -` — and omits commands the machine cannot run.
- The presenter renders these commands through `rich.markup.escape()` so package names
  containing brackets (for example `[linux]`) cannot raise `MarkupError`.

### Consequences

- Recovery output is copy-pasteable and honest about machine capabilities.
- Root-owned retention backups are deleted with `sudo rm -f` (`delete_backups()`); a plain
  `unlink()` would raise `PermissionError`.
- Foreign packages remain a documented manual step; the tool does not pretend to automate them.

### Evidence

[`archcare.services.recovery_service`][], [`archcare.tasks.system_update`][],
[`archcare.utils.system_update`][],
[`SystemUpdateDetails`][archcare.core.task_details.SystemUpdateDetails],
[`TaskPresenter.render_recovery`][archcare.cli.presenters.task_presenter.TaskPresenter.render_recovery].

---

## ADR-013 — Test strategy and quality gates

### Context

Mocking everything produces tests that pass while production breaks; mocking nothing makes the
suite depend on a real Arch install. The OS boundary is the only place where a fake is clearly
justified.

### Decision

- **Unit tests** mirror `src/archcare/` one-to-one and use real Pydantic models. Mocks are
  specced (`MagicMock(spec=...)`) and applied with `mocker.patch.object`, not stacked
  decorators.
- **Integration tests** drive the real CLI through `CliRunner` with a real `AppContext` and
  real files under `tmp_path`. Only `utils/system.py` process wrappers and desktop
  notifications are mocked.
- Pytest uses `importlib` import mode; coverage is reported with `pytest-cov`; mocking uses
  `pytest-mock`.
- Gates run in this order and must all pass:
    1. `uv run ruff check`
    2. `uv run ruff format --check` (including Python code blocks in `docs/`)
    3. `uv run pytest`
    4. `uv run ty check`
    5. docs: `uv run python scripts/gen_api_docs.py` then `uv run zensical build --strict`
- Releases build a standalone binary with Nuitka (`scripts/build.sh`).

### Consequences

- New OS-touching behavior has exactly one place to fake; everything else must work for real.
- A test that needs a global mock is a signal that a port is missing (ADR-003).
- Documentation builds are part of correctness, not an afterthought.

### Evidence

`tests/unit/`, `tests/integration/`, `pyproject.toml` (`[tool.pytest.ini_options]`),
`justfile`, `zensical.toml`.

---

## Cross-cutting invariants

A change is architecturally wrong if it violates any of these:

1. `core/` or `config/` imports `cli/` or `services/`.
2. A task prints or constructs a Rich object instead of returning typed details.
3. A new collaborator is reached through a global instead of `AppContext`/`TaskDependencies`.
4. A task is added without a registry descriptor and a default config entry.
5. Configuration or state is written outside `ConfigLoader`/`TaskExecutor`.
6. `subprocess` is imported outside `utils/system.py`.
7. A prompt-capable launch can occur while `RichProgress` is live.
8. Recovery output contains a command the current machine cannot execute.

## Known limitations

- Task registration is static by design; there is no plugin discovery.
- Recovery automation covers pacman/snapper only; foreign (AUR) packages require manual
  reinstatement.
- Interactive overrides of not-due tasks are only offered when a terminal is attached.

## Keeping the embedded copy in sync

Agents read this document from the codebase-memory graph, which stores its own copy. When a
decision changes, edit this page, then refresh the graph copy with `manage_adr(mode="update")`
and re-index with persistence so the shared artifact carries the new text.
