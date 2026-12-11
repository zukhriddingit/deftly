# The benchmark

[`eval-bench/`](../eval-bench/) measures what compiling a run into a skill buys over asking a model at every step. It also measures what survives when the interface changes.

## Tasks

There are 31 tasks.

| Kind | Tasks |
|---|---|
| Built-in Mac apps | System Settings (Dark Mode, Dock, clock, hot corner, app shortcut, About), Finder (new folder, rename, move), Preview (export, resize, rotate), TextEdit (replace a word, save as plain text), Notes (search), Calendar (month view), Automator (build a Quick Action) |
| Dense apps | Safari (export CSV), Chrome (a download prompt, the DevTools console), VS Code (new file, quick open, edit JSON, sort lines), Cursor (find and replace), Shotcut (trim a clip, fade out) |
| Local web apps | an exporter, a modal form, a settings page, a toolbar editor, a project wizard |

Each task has a checked end state: a file on disk, a setting read back, or the web app's own record of what was submitted. Success is never the agent's own claim. A run whose agent says "done" while the end state is wrong counts as a *silent failure*.

## Arms

| Arm | What the model gets at each step |
|---|---|
| **A** | Only the window screenshot. It answers with a point. |
| **B** | The accessibility tree as numbered controls, the screenshot with those numbers drawn on, and a close-up. It answers with a number. |
| **C** | The first run is arm B, and the run is compiled into a skill. Later runs replay the skill with no model call and repair a broken step with one. |

## Drift

Each task runs:
1. cold;
2. again;
3. against a changed interface.

The changes are:
- controls moved;
- labels renamed;
- labels and identifiers renamed;
- an unexpected popup;
- all of these at once;
- for the Mac apps, Dark appearance or different data.

## The final run

`full-haiku-50`, on Claude Haiku 5.5, in a macOS VM with one display:
- 346 runs: 327 measured and 19 verification runs.
- 164 minutes, $1.15 in all.
- No harness or core errors.

| Arm | Passed | Median time when it passed |
|---|---|---|
| A: screenshot only | 90 / 109 | 20.4 s |
| B: accessibility tree + marks | 107 / 109 | 19.2 s |
| C: compiled skill + repair | **109 / 109** | **8.8 s** |

**Arm C.**
- All 31 learning runs compiled.
- All 78 replays passed: 59 with no model call, and 19 after a one-step repair.
- Every drift type passed: moved 17/17, renamed 5/5, renamed identifiers 5/5, popup 6/6, combined 5/5, appearance and data 9/9.
- The median replay took 6.1 s.

**Arm B's 2 failures were the destructive gate working.** The model clicked a delete button, the plan waited for a Space nobody pressed, and it timed out.

**Arm A's 19 failures:**
- 7 hit the step limit or chose an invalid action in Preview.
- 7 said "done" with the wrong end state.
- The rest ran out of steps or typed with no field focused.

**About Space presses.** In this run the harness pressed Space for the confirmations a task's own prompt asks for (`--stand-in-confirm`), such as a replace sheet. That flag never approves a step the model labeled destructive on its own.

## Run it yourself

The simulated benchmark needs nothing but the checkout: a scripted model drives the real core against a simulated Mac.

```bash
make eval-sim
```

The real benchmark runs in a [Tart](https://tart.run) macOS VM, so it never touches your own desktop. [`eval-bench/vm/README.md`](../eval-bench/vm/README.md) covers:
- preparing a base VM;
- starting a dedicated core;
- the `run_in_vm.py` driver.

Real runs cost money: a full run is about $1 to $2 with Claude Haiku 5.5. Keep the Mac on power with its lid open while one runs.
