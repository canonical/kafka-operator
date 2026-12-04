# Tutorial testing with Spread

Automated tests that run the documentation tutorial end-to-end inside a
Multipass VM. Shell commands are extracted from the Markdown tutorial pages
and executed sequentially by the [Spread](https://github.com/canonical/spread)
test framework.

## Overview

The tutorial Markdown files under `docs/tutorial/` are the single source of
truth. Test metadata, wait points, assertions, and hidden commands are all
expressed as HTML comments inside those files — invisible to readers but
consumed by `extract_commands.py`.

The generation pipeline:

1. Each `docs/tutorial/<page>.md` that contains a `<!-- test:spread ... -->`
   metadata block maps to a `tests/tutorial/<page>.sh` script and a
   `tests/tutorial/<page>/task.yaml` Spread task. Execution order is
   determined by the `priority` field in the spread metadata, not filenames.
2. `extract_commands.py` extracts `` ```shell `` fenced blocks, processes
   annotations, and writes both the `.sh` script and `task.yaml`. It supports
   a **directory mode** (`extract_commands.py <input_dir> <output_dir>`) that
   auto-discovers all `.md` files with spread metadata, as well as explicit
   `<input.md> <output.sh>` pairs.
3. Generation is driven either by **tox** (`tox -e tutorial-extract`) or by
   the **Makefile** (`make -f tests/tutorial/Makefile extract`). Both use
   directory discovery mode by default.

Generated files (`.sh` and `task.yaml`) are **not stored in git**. They must
be generated locally before running Spread.

## Prerequisites

- Ubuntu host machine (tested on 24.04)
- [Multipass](https://documentation.ubuntu.com/multipass/latest/how-to-guides/install-multipass/)
- [Go](https://go.dev/doc/install)
- [Spread](https://github.com/canonical/spread) installed via Go (**not** as a snap):
  ```bash
  go install github.com/canonical/spread/cmd/spread@latest
  ```
- Python 3 and `make` (usually pre-installed on Ubuntu)

## Quick start

From a fresh clone:

```bash
git clone <repo-url> && cd kafka-operator

# 1. Generate the .sh scripts and task.yaml files from Markdown sources.
tox -e tutorial-extract

# 2. Run the full tutorial test suite (extract + spread).
#    Runs all stages even if earlier ones fail.
tox -e tutorial
```

Alternatively, you can use the Makefile directly:

```bash
make -f tests/tutorial/Makefile extract   # step 1
make -f tests/tutorial/Makefile test      # steps 1+2 (abort on first failure)
```

The `tox -e tutorial` env runs in **continue mode** (no `-abend`), executing
all stages even if earlier ones fail. This is the mode used by CI.

The Makefile `test` target uses `-abend` to stop immediately on the first
failure — more useful during local development.

### Run modes

| tox / Make                                 | Spread flags        | Behaviour                                                     |
|--------------------------------------------|---------------------|---------------------------------------------------------------|
| `tox -e tutorial` / `make … test-continue` | `-vv`               | Run all stages even if earlier ones fail (CI default)         |
| `tox -e tutorial-extract` / `make … extract` | —                 | Generate scripts only (no Spread run)                         |
| `make … test`                              | `-abend -vv`        | Abort on first failure, tear down VM                          |
| `make … test-debug`                        | `-vv -debug`        | Drop into an interactive VM shell on failure                  |

**`test-debug`** is the most useful mode during development. When a step fails,
Spread pauses and prints SSH credentials for the VM. You can SSH in, inspect
`juju status`, read logs, re-run commands by hand, then type `exit` (or
`Ctrl+D`) to let Spread continue. Spread does not accept `-abend` together
with `-debug`, so after you exit the shell it runs the remaining stages and
then tears down the VM. Example:

```bash
make -f tests/tutorial/Makefile test-debug
```

On failure you'll see output like:

```
2026-04-11 20:13:23 Debug shell on multipass:ubuntu-24.04-64 for multipass:ubuntu-24.04-64:tests/tutorial/integrate-with-client-applications
2026-04-11 20:13:23   Address: 10.189.154.39:22
2026-04-11 20:13:23   User:    root
2026-04-11 20:13:23   Password: 6d11d3739e023950
```

Use those credentials to SSH in:

```bash
ssh root@10.189.154.39     # password from the output above
cd /charmed-kafka
juju status                 # inspect the model
bash tests/tutorial/integrate-with-client-applications.sh   # re-run the failing script
```

When done, exit the shell. Spread runs the remaining stages and tears down
the VM. To keep the VM after the run, add `-reuse`, for example
`make -f tests/tutorial/Makefile SPREAD="spread -reuse" test-debug`, and
remove it later by running `spread -discard` from the project root.

### Running directly with `spread`

You can also call `spread` directly for finer control:

```bash
# Abort on first failure (recommended for sequential tutorial):
spread -abend -vv multipass:ubuntu-24.04-64:tests/tutorial/

# Run all stages regardless of failures:
spread -vv multipass:ubuntu-24.04-64:tests/tutorial/

# Debug mode — interactive shell on failure (cannot be combined with -abend):
spread -vv -debug multipass:ubuntu-24.04-64:tests/tutorial/

# Collect failure logs of every stage into ./.spread-artifacts:
spread -vv -artifacts=./.spread-artifacts multipass:ubuntu-24.04-64:tests/tutorial/

# Run a single stage:
spread -abend -vv multipass:ubuntu-24.04-64:tests/tutorial/deploy
```

Resource defaults (override with env vars):

| Variable          | Default | Purpose                |
|-------------------|---------|------------------------|
| `SPREAD_VM_CPUS`  | `8`     | Multipass VM CPU count |
| `SPREAD_VM_MEM`   | `16G`   | Multipass VM RAM       |
| `SPREAD_VM_DISK`  | `50G`   | Multipass VM disk      |

## Memory report

The suite measures the RAM used by the whole test VM (the Juju controller,
the LXD containers and all units) as `MemTotal - MemAvailable`, every 10
seconds. `tests/tutorial/memory-monitor.sh` runs as a systemd unit inside the
VM and keeps the peak for each stage (Spread task) and for the whole run.

The full report is printed at the end of the run, just before the Spread
summary. It lists the peak for every stage, the overall peak with its stage
and time, and the VM memory size. When a stage fails, the memory report is
also part of the collected logs (see below).

Notes:

- Spikes shorter than the sampling interval may be missed.
- If the peak reaches 95% of the VM memory, the report warns that the VM size
  capped the result. Raise `SPREAD_VM_MEM` and re-run to measure the real
  requirement.

## Logs on failure

When a stage fails, Spread runs the suite's `debug-each` script, which calls
`tests/tutorial/collect-logs.sh` inside the VM. It gathers:

| File                           | Content                                              |
|--------------------------------|------------------------------------------------------|
| `juju-status-<model>.txt`      | `juju status --relations --storage` of every model   |
| `juju-debug-log-<model>.txt`   | Full `juju debug-log --replay --no-tail`             |
| `memory-report.txt`            | Memory peaks recorded so far                         |
| `system.txt`                   | `free -m`, `df -h /` and OOM events from `dmesg`     |

The Spread log shows a condensed version: the `juju status`, the last 5000
lines of `juju debug-log` (override with `TUTORIAL_DEBUG_LOG_TAIL`), and the
memory and system information.

The files are registered as task artifacts (`artifacts: [logs]` in the
generated `task.yaml`), so Spread copies them out of the VM before it is
destroyed. They are saved on the host under:

```text
.spread-artifacts/multipass:ubuntu-24.04-64:tests/tutorial/<stage>/logs/
```

`tox -e tutorial` and the Makefile `test*` targets pass `-artifacts` for you
and clear the directory first. In CI, the workflow packs this directory and
uploads it as the `tutorial-logs` workflow artifact, also when the job fails.

With `-abend` (`make … test`), Spread stops at the first failure without
fetching artifacts or running restore scripts, so only the condensed output in
the Spread log is kept. The memory report is then printed by the backend
`discard` script, visible with `-vv`. Use `make … test-continue` to keep the
log files, or add `-reuse` to keep the VM.

## CI

Tutorial tests run automatically in GitHub Actions via
`.github/workflows/tutorial-tests.yaml`. The workflow:

- **Triggers**: manual dispatch, `workflow_call` (from other workflows),
  and monthly schedule (1st of every month at 03:00 UTC).
- **Runner**: self-hosted `xlarge` with KVM support (required by Multipass).
- **Mode**: continue (`-vv`, no `-abend`) — runs all stages and reports
  all failures.
- **Logs**: the `tutorial-logs` artifact holds the logs of failed stages
  (see [Logs on failure](#logs-on-failure)).
- **Promotion gate**: the `promote.yaml` workflow calls `tutorial-tests.yaml`
  when promoting from `beta` to `candidate`.

To trigger manually:

```bash
gh workflow run tutorial-tests.yaml --ref <branch>
gh run watch
```

## Adding a new tutorial page

1. Add a `<!-- test:spread ... -->` block to the Markdown file with `priority`
   and `kill-timeout` (see below). This is what makes the file discoverable
   by `extract_commands.py`.
2. Register the page in the `SCRIPTS` variable in `tests/tutorial/Makefile`
   so that `make all` can track it for incremental (timestamp-based) rebuilds.
   `tox` uses directory discovery and does **not** need updating.
3. Run `tox -e tutorial-extract` (or `make -f tests/tutorial/Makefile extract`)
   to generate both the `.sh` script and `task.yaml`.

## Annotation reference

Annotations are HTML comments in the Markdown source. Only `` ```shell ``
fences are extracted; other tags (`` ```bash ``, `` ```text ``) are ignored.

Available annotations:

- [`<!-- test:skip -->`](#-test-skip-) — skip the next shell block
- [`<!-- test:wait -->`](#-test-wait---seconds-n-) — emit a sleep
- [`<!-- test:await-idle -->`](#-test-await-idle---timeout-s---allow-blocked-app1app2-) — wait for all units to be active/idle
- [`<!-- test:run-with-timeout -->`](#-test-run-with-timeout---seconds-n-) — run next block with a timeout
- [`<!-- test:set-variables -->`](#-test-set-variables--) — capture command output into variables
- [`<!-- test:run -->`](#-test-run--) — hidden commands (not rendered)
- [`<!-- test:assert -->`](#-test-assert--) — hidden assertions
- [`<!-- test:spread -->`](#-test-spread--) — Spread task metadata

### `<!-- test:skip -->`

Skip the next `` ```shell `` block.

### `<!-- test:wait --seconds N -->`

Emit `sleep N` at that point in the script.

### `<!-- test:await-idle --timeout S --allow-blocked APP1,APP2 -->`

Emit a `wait_idle` call (from `helpers.sh`) that polls `juju status` until all
units are `active/idle`. `--timeout` is in seconds (default: 1200).
`--allow-blocked` lists apps permitted to be in `blocked` state
(comma-separated).

### `<!-- test:run-with-timeout --seconds N -->`

Run the next `` ```shell `` block inside `timeout N`; ignore exit code.

### `<!-- test:set-variables ... -->`

Run a command and extract named fields into shell variables. Subsequent
`<field>` placeholders in shell blocks are auto-replaced with `${VAR}`.

```
<!-- test:set-variables
command: juju run data-integrator/leader get-credentials
KAFKA_USERNAME: username
KAFKA_PASSWORD: password
-->
```

### `<!-- test:run ... -->`

Emit hidden shell commands (not visible in rendered docs).

### `<!-- test:assert ... -->`

Like `test:run` but marked as an assertion. Relies on `set -e` to abort on
failure. Use `jq -e`, `grep -q`, or `test` for checks.

```
<!-- test:assert
juju status --format json | jq -e '.applications.kafka.units | length == 3'
-->
```

### `<!-- test:spread ... -->`

Spread task metadata. Used to generate `task.yaml`. Not emitted into scripts.

```
<!-- test:spread
priority: 200
kill-timeout: 30m
-->
```
