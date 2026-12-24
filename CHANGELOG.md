## v0.9.0 (2026-12-24)

### Feat

- **cli**: enhance troubleshooting by logging the error before exitting non-zero
- **logging**: add log handler for non-interactive task runs
- **services**: add journald paths to systemd service template's `ReadWritePaths` variable
- **cli**: register the task in the registry
- **tasks**: implement `journal-cleanup` task
- **presenters**: add journal cleanup detail formatter
- **core**: add journal cleanup task details
- **config**: add journal cleanup settings
- **utils**: add journal cleanup helpers

### Fix

- **executor**: fix next due calculation logic for first-run tasks

### Refactor

- **services**: extract required packages to a constant mapping

## v0.8.0 (2026-10-24)

### Feat

- **progress**: improve spinner render handling by only removing the spinner from `Progress` instance
- **cli**: add `is_live` property and an injectable console to `RichProgress` for easier testing

## v0.7.3 (2026-10-21)

### Fix

- **tasks**: fix backup removal logic and sudo prompts not appearing
- **utils**: add new helpers

### Refactor

- **utils**: alias `subprocess.run` to `_launch` for single mocking point

## v0.7.2 (2026-10-18)

### Fix

- **core**: fix D-Bus rejecting another user connecting to it
- add D-Bus session address to systemd template

### Refactor

- **progress**: fix ty deprecation warning

## v0.7.1 (2026-10-18)

### Fix

- **interaction**: resolve ty invalid-argument-type warning

### Refactor

- **tasks**: update constructor signature of every overriding task
- **cli**: update executor property to reflect the changes
- **core**: add `TaskDependencies` for collaborator bundling and update constructor signatures

## v0.7.0 (2026-10-15)

### Feat

- make stale mirrorlist threshold configurable
- **maintenance-check**: improve skip reason recommendation messages
- **tasks**: made unread news acknowledgement interactive
- **core**: add interaction port to `BaseTask` to handle user interaction
- **config**: add new setting and `TaskState` field
- **utils**: improve unread arch news helpers by adding `paru -Pw` as fallback
- add `reflector` to the `setup check-deps` command
- **system-update**: add more checks to pre-check hook

### Fix

- **presenters**: escape Rich markup for logs and error messages
- **executor**: fix `NO_WORK_NEEDED` skip not advancing the next due
- update `system-update` task to use the improved reboot detection strategy
- **utils**: add helper for detecting installed kernels and running kernel
- **tasks**: fix wrong installation hint for installing `paru`

### Refactor

- **config**: remove dead enum

## v0.6.0 (2026-10-04)

### Feat

- **cli**: add presenter and CLI command for recovery service
- **services**: add recovery service
- **utils**: add helper to build restore script
- **cli**: add formatter for `system-update` task and registered it
- **tasks**: add `system-update` task implementation
- **cli**: add `setup check-deps` command to the CLI for verifying software dependencies
- **services**: add `check_dependencies` method to `ConfigService`
- **utils**: add required helpers for system update
- **core**: add system update task details dataclass
- **config**: add system update-specific settings and a new computed field

### Fix

- **config**: fix inconsistent formatting of built settings.toml file and add guidance header
- **loader**: fix `health-check` and `system-update` settings silently not overwriting defaults
- **system-update**: fix task hanging due to sudo prompt not appearing

## v0.5.0 (2026-09-24)

### Feat

- add health check task settings
- add backup retention count to mirrorlist settings

### Refactor

- **executor**: simplify `TaskExecutor` arguments by bundling the ports into a separate dataclass
- simplify `run_command` arguments by introducing `CommandOptions` dataclass
- simplify function signatures by introducing payload dataclasses
- **tasks**: simplify function signature and return statements

### Perf

- use list extend with generator expression instead of repeated append calls in a for-loop

## v0.4.0 (2026-09-20)

### Feat

- **config**: improve warning threshold validation

### Refactor

- **core**: made BaseTask.name a read-only property and update the affected unit tests

## v0.4.0rc0 (2026-09-13)

### Feat

- **executor**: improve skip message readability

## v0.3.1 (2026-08-31)

### Fix

- **core**: fix wrong error message for an unregistered task

### Refactor

- **config**: move enums to a dedicated module and update imports
- move base task to core layer for architectural consistency
- move user module to config layer for consistency
- **commands**: move the help messages out of the docstrings
- **config**: remove dead code
- remove dead code

## v0.3.0 (2026-08-14)

### Feat

- **loader**: add missing save methods for consistency

### Fix

- **loader**: add user to excluded fields so it doesn't get written in settings.toml

### Refactor

- **loader**: use factory functions and tomlkit to build default config files
- **loader**: update the methods to use tomlkit instead

### Perf

- **loader**: remove unnecessary roundtrip

## v0.2.1 (2026-08-12)

### Refactor

- **utils**: remove dead code
- organize imports
- **utils**: move logging to config layer for architectural consistency
- fix imports to conform with the layered architecture

## v0.2.0 (2026-08-10)

### Feat

- add progress reporting support to task execution
- add progress reporting support to task implementations

### Refactor

- **core**: update interaction and notification manager attributes for encapsulation

## v0.1.2 (2026-08-02)

## v0.1.2rc0 (2026-08-01)

## v0.1.2b0 (2026-07-30)

## v0.1.2a0 (2026-07-30)

## v0.1.1 (2026-07-29)

## v0.1.0 (2026-07-29)
