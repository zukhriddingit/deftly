# Running a benchmark in a Tart clone

The driver runs on the host. The prepared base boots into the `admin` Aqua session with one display, the guest agent, `/opt/homebrew/bin/uv`, and `/Users/admin/handiwork/bin/HandiworkDaemon`. Install the apps for the selected tasks in the base. The full suite uses Chrome, Cursor and Visual Studio Code as well as the built-in apps. The two VS Code tasks added here use the English Command Palette and editor. Guest fixtures assume English macOS, Light appearance, and scratch app windows that the task can close during undo.

Start a dedicated core on the host with the Anthropic key in the host's `agent-core/.env`. Set `HANDIWORK_ANTHROPIC_MODEL=claude-haiku-5-5` on the command line: the core's default is Opus. Once the clone has booted (the core can bind to the bridge only then), the driver waits up to 120 s for the core and stops before running anything unless its `/health` reports the benchmark model (`--expect-model`, default `claude-haiku-5-5`; `any` skips the check). This example creates a fresh database for the session. The bridge address must be available when the core starts. Use the guest daemon as this core's only daemon.

The core refuses to listen on the bridge without an API token. Choose one per session and export it in both host terminals; the driver hands it to the guest on stdin and never prints it.

```sh
export HANDIWORK_API_TOKEN=$(openssl rand -hex 24)
bench_db_dir=$(mktemp -d)
HANDIWORK_HOST=192.168.64.1 HANDIWORK_PORT=18420 HANDIWORK_VLM=anthropic HANDIWORK_ANTHROPIC_MODEL=claude-haiku-5-5 \
  HANDIWORK_MEMORY=off HANDIWORK_BENCHMARK_DB=1 HANDIWORK_DB_PATH="$bench_db_dir/benchmark.db" \
  uv run --project agent-core python -m handiwork_core
```

Build the benchmark daemon and pass it to the driver with `--daemon`. From a second host terminal at the repository root, with the same `HANDIWORK_API_TOKEN` exported, replace `tahoe-prepared` with the base name. Omit `--tasks` to run the full real suite. The default budget for one invocation is $2.

```sh
(cd macos-daemon && swift build -c release -Xswiftc -DHANDIWORK_BENCHMARK --build-path .build-bench)
python3 eval-bench/vm/run_in_vm.py tahoe-prepared \
  --daemon macos-daemon/.build-bench/release/HandiworkDaemon \
  --tasks native_textedit_replace_word,dense_safari_export_csv --arms b --budget-usd 0.50
```

Each invocation creates a fresh named clone and a fresh output directory. A read-only share contains the harness source, task fixtures, dependency lock and schemas. The guest copies these from `/Volumes/My Shared Files/handiwork` into `/Users/admin/handiwork/repo`. The driver starts the guest daemon with `HANDIWORK_WS_URL=ws://192.168.64.1:18420/ws` and passes `--core-url http://192.168.64.1:18420` and `HANDIWORK_API_TOKEN` to the guest runner, which sends it as `X-Handiwork-Token` on every core request. The guest daemon uses the same header on its WebSocket upgrade. The guest sets `HANDIWORK_BENCHMARK_AUTOPILOT=1` to enable Autopilot, exempt System Settings and accept stand-in Space confirmations. The switch applies only to the bare daemon binary so a packaged Handiwork.app always enforces its normal approval policy. The host checkout, environment files and model credentials stay on the host.

The guest exports the session directory to `eval-bench/results/vm/<run-name>/` before the driver removes the clone, including partial rows if the runner fails. If that copy fails, or `--record` was given and no `screen.mov` arrived, the driver stops the clone without deleting it, exits with an error and prints the commands that copy the results out (and show the recorder's log) before removing the clone. Join `runs.jsonl` and `runs_meta.jsonl` by `run_id` for VM provenance and appearance drift. The existing analysis reads both files. A run that reaches the TextEdit Replace sheet can require the daemon's normal destructive-action confirmation.

## Interpreting a session

The runner checks app installation once per real task. If the app is absent or a cell cannot prepare its starting state, the runner records the task ID and reason in the session summary and a sidecar entry with `logged: false`. It skips the remaining cells of that task. A failed setup also increments `harness_errors` and retains its trace. Earlier completed attempts keep their rows.

Guest Chrome gets a fresh profile per session with first-run screens disabled. In VM mode an explicit `--browser-profile-dir` selects the parent directory for that temporary profile. Browser-task cleanup quits the guest browser between cells.

The progress log and session summary show known spend and the budget bound in USD. Each unknown cloud call reserves 8,000 input and 16,000 output tokens at the model's rates from the core's pricing TOML, included in the guest share. An unlisted model uses the largest reservation in that table. Telemetry identifies incomplete usage at run level, so a partially priced run keeps its known subtotal and reserves for every reported call. If the whole result is missing, the runner reserves for the requested step limit plus two calls for completion and verification. The bound controls the budget between runs. Rows with unknown cost keep `estimated_cost_usd: null`.

Sandbox grading checks the submitted artifact and the final snapshot, and requires one submission. The sidecar records `submissions` and `end_state_matches`. The duplicate-actions column counts measured runs with a matching final state and multiple submissions. Scratch-file tasks compare the final directory against the setup inventory and the declared output path. Unexpected entries appear in `extra_files`. This final inventory cannot distinguish two identical writes to the same path.

## Recording the guest screen

`--record` records the guest's screen for the whole session to `screen.mov` in the results directory, with the guest time it started in `record_start.txt`. It first closes the notification alerts a fresh clone shows after login. `--drift-types` limits run 3 to the listed drift types, for example `combined`.

While recording, the guest closes new notification alerts every ten seconds. The loop stops with the recording. Repeat `--daemon-env NAME=MS` to adjust `HANDIWORK_GLIDE_MS`, `HANDIWORK_AUTOCONFIRM_MS` or `HANDIWORK_SETTLE_MS` for a recording.
