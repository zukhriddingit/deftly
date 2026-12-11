# Handiwork — one place for every build, test and run command.
# Run from the repo root.

SHELL := /bin/bash
.DEFAULT_GOAL := help

# Without Xcode, `swift test` cannot find the Testing framework by itself.
CLT_FW  := /Library/Developer/CommandLineTools/Library/Developer/Frameworks
CLT_LIB := /Library/Developer/CommandLineTools/Library/Developer/usr/lib
ifneq (,$(findstring CommandLineTools,$(shell xcode-select -p 2>/dev/null)))
SWIFT_TEST_FLAGS := -Xswiftc -F$(CLT_FW) -Xlinker -F$(CLT_FW) -Xlinker -rpath -Xlinker $(CLT_FW) -Xlinker -rpath -Xlinker $(CLT_LIB)
endif

VALIDATE := uv run --project agent-core python shared/schemas/validate.py
DAEMON   := macos-daemon/.build/debug/HandiworkDaemon

.PHONY: help
help:
	@echo "make validate-schemas   check the bundled example messages against the schemas"
	@echo "make build-swift        build the macOS daemon"
	@echo "make test-swift         build, unit-test and contract-check the daemon"
	@echo "make test-core          unit-test and lint the Python core"
	@echo "make test-eval          unit-test and lint the benchmark harness"
	@echo "make test-mcp           unit-test and lint the MCP server for coding agents (plugins/handiwork)"
	@echo "make test               all of the above"
	@echo "make core               run the Python core (port 18420)"
	@echo "make daemon             run the macOS daemon (menu bar)"
	@echo "make app                package the daemon as build/Handiwork.app (its own permission entry)"
	@echo "make app-run            start build/Handiwork.app; logs go to build/daemon.log"
	@echo "make app-stop           stop build/Handiwork.app"
	@echo "make dev                run core and daemon together; Ctrl-C stops both"
	@echo "make eval-sim           full benchmark against the simulated daemon and mock model, then charts"
	@echo "make eval               real benchmark (needs the daemon running, permissions and a model key)"

.PHONY: validate-schemas
validate-schemas:
	$(VALIDATE)

.PHONY: build-swift
build-swift:
	@mkdir -p macos-daemon/.build
	cd macos-daemon && swift build 2>&1 | tee .build/build.log; test $${PIPESTATUS[0]} -eq 0
	@if grep -q "warning:" macos-daemon/.build/build.log; then echo "Swift build produced warnings (see macos-daemon/.build/build.log)"; exit 1; fi

.PHONY: test-swift
test-swift: build-swift
	cd macos-daemon && swift test $(SWIFT_TEST_FLAGS)
	rm -rf macos-daemon/.build/fixtures && mkdir -p macos-daemon/.build/fixtures
	$(DAEMON) --emit-fixtures macos-daemon/.build/fixtures
	$(VALIDATE) --ipc-dir macos-daemon/.build/fixtures

.PHONY: test-core
test-core:
	cd agent-core && uv sync -q && uv run pytest -q && uv run ruff check

.PHONY: test-eval
test-eval:
	cd eval-bench && uv sync -q && uv run pytest -q && uv run ruff check

.PHONY: test-mcp
test-mcp:
	cd plugins/handiwork/server && uv sync -q && uv run pytest -q && uv run ruff check && uv run ruff format --check

.PHONY: test
test: validate-schemas test-swift test-core test-eval test-mcp

.PHONY: core
core:
	cd agent-core && uv run python -m handiwork_core

.PHONY: daemon
daemon: build-swift
	$(DAEMON)

APP := build/Handiwork.app

.PHONY: app
app: build-swift
	scripts/make-app.sh

# `open` starts the app through the system launcher, so macOS files its
# permissions under HandiworkDaemon itself and not under the shell that ran make.
.PHONY: app-run
app-run: app
	@pkill -x HandiworkDaemon 2>/dev/null || true
	@mkdir -p build
	open -n -g "$(APP)" --stdout "$(CURDIR)/build/daemon.log" --stderr "$(CURDIR)/build/daemon.log"
	@echo "Handiwork started. Log: build/daemon.log"

.PHONY: app-stop
app-stop:
	@pkill -x HandiworkDaemon 2>/dev/null && echo "stopped" || echo "not running"

.PHONY: dev
dev: build-swift
	@trap 'kill 0' INT TERM EXIT; \
	(cd agent-core && uv run python -m handiwork_core) & \
	sleep 1.5; $(DAEMON) & \
	wait

.PHONY: eval-sim
eval-sim:
	cd eval-bench && uv run python runner.py --mode sim && uv run python analyze.py

.PHONY: eval
eval:
	cd eval-bench && uv run python runner.py --mode real && uv run python analyze.py
