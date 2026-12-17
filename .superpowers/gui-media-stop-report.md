# GUI owned-media Stop fix

## Outcome and scope

Implemented the approved bounded Stop fix in `feat/gui-fluent-controls`, based on
`94ec933`, in `/Users/portz/.local/share/opencode/worktree/8f6b3f/gui-fluent-controls`.
No agents spawned, merges/pushes, original-checkout edits, process discovery, or
signals to existing user processes. Tests signal only children created by their
own local fixtures. Existing untracked live-progress review files were preserved.

Changed production files:

- `src/tenmin/media_cancel.py`: new GUI-opt-in, context-local media ownership and
  thread-safe cancellation notification; off-UI supervisor terminates registered
  children, allows 0.5 seconds for termination, then kills/reaps if necessary.
- `src/tenmin/gui/pipeline_worker.py`: establishes the scope around `asyncio.run`,
  notifies it on Stop, retains asynchronous cancellation, and emits stopped only
  after execution/executor/scope cleanup. Suppresses duplicate cancellation of a
  task already interrupted by a synchronous cancellation checkpoint.
- `src/tenmin/render/ffmpeg.py`: routes all process launches through the ownership
  boundary: `run`, progress, raw frames, PCM, field/capability probes, and font
  probes. Checks cancellation at frame/progress boundaries. Exception paths reap
  children and join stderr drainers before unwinding.
- `src/tenmin/atomic.py`: checks cancellation before starting an atomic write and
  immediately before publishing; cancelled writes remove their own `.part` and
  retain previously successful artifacts.

Added `tests/test_gui_media_stop.py` (22 regression/ownership/lifecycle cases).
`config.py`, `pipeline.py`, and `tests/test_pipeline.py` were not changed.
The controller/global-lock implementation was not changed.

## Root cause

`PipelineWorker.request_stop` previously only queued `task.cancel` on its worker
event loop. `run_pipeline` calls synchronous ingest/audio/render work on that
same thread. Blocking rawvideo reads, progress reads, and subprocess capture
prevent the loop from executing the queued cancellation. Consequently ffmpeg
kept OCRing while the GUI remained 正在停止.

An additional regression emerged under real-process testing: once synchronous
I/O raises cancellation, the already queued `task.cancel` can run at an `await`
inside the coroutine's `finally`, interrupting provider/other asynchronous
cleanup a second time. A per-scope set of tasks that have received synchronous
cancellation prevents that second delivery without suppressing cancellation for
other tasks or executor-based media work.

## Ownership and cleanup evidence

- Each GUI worker owns a separate cancellation scope. Context propagation covers
  its asyncio tasks and `asyncio.to_thread` calls; CLI calls without a scope still
  use the original `subprocess.run`/`Popen` behavior.
- Stop sets events and queues loop work; it does not wait for spawn, pipes, child
  exit, or the scope's registration lock. Fixtures assert request duration below
  0.2 seconds, including a delayed real `Popen` return/registration race.
- A launch checks cancellation under its ownership lock before calling `Popen`.
  If Stop arrives during an already-entered launch, the resulting child is
  registered and supervised before being exposed; subsequent launches are refused.
- Real local Python executables block in raw-frame, progress, capture, PCM, field
  probe, capability probe, and font probe paths. They write 200 KB to stderr to
  exercise draining/capture, and optionally ignore SIGTERM. All stop within the
  tests' 2.5-second completion deadline.
- Stopped handlers verify `os.kill(pid, 0)` raises `ProcessLookupError`, and
  `os.waitpid(pid, WNOHANG)` raises `ChildProcessError`: the child is gone and
  already reaped, not merely signalled. They also verify the cleanup flag, absence
  of `.part`, retention of old artifacts, and exactly one stopped terminal result.
- A frame-callback fixture pauses during its first frame. After Stop and callback
  release, no second frame is delivered and no successful OCR cache is written.
- Two simultaneous workers demonstrate cancellation isolation with both direct
  and executor-based media work. The unrelated child's PID remains live until its
  own worker receives Stop.
- Pre-cancelled scopes cannot spawn or publish. Cancellation between writing a
  part and publishing removes the part and preserves the previous artifact.
  Existing worker tests also cover pre-start Stop, Stop during task construction,
  repeated Stop, and single terminal-signal behavior.
- A real-controller lifecycle test gates asynchronous cleanup after the child is
  reaped. Until release, no stopped signal is emitted, the first controller stays
  running/pending, and a second controller cannot acquire the global lock. After
  cleanup/finished, a subsequent controller run actually executes successfully.

## TDD RED and GREEN

Tests were written before the initial production change. Initial RED:

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_media_stop.py -q -x
0 passed, 1 failed in 3.42s
test_stop_interrupts_blocking_media_reaps_before_signal_and_preserves_artifact[False-raw]
pytestqt.exceptions.TimeoutError: Signal not emitted after 2500 ms
```

The RED fixture explicitly killed only its own child in `finally`, so it did not
leave the reproduced blocking process behind.

Second RED, before duplicate-cancellation suppression:

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_media_stop.py -q -k cleanup_twice
0 passed, 1 failed in 0.55s
test_sync_stop_does_not_cancel_async_cleanup_twice
assert cleaned.is_set()  # False: queued cancellation interrupted async finally
```

Final targeted GREEN:

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_media_stop.py tests/test_gui_pipeline_worker.py tests/test_gui_pipeline_controller.py tests/test_render_ffmpeg.py tests/test_atomic.py tests/test_ocr.py -q
282 passed, 1 skipped in 22.04s
```

Final full GREEN:

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q
4684 passed, 62 skipped in 71.60s
```

Ruff lint on all five changed/new Python files: `All checks passed!`.
`git diff --check`: exit 0. No pytest/pipeline command used an RTK prefix.
Whole-file `ruff format --check` flags two existing files (`pipeline_worker.py`
and `ffmpeg.py`); checking their HEAD contents through the same formatter also
exits 1. Their unrelated baseline formatting was intentionally not rewritten.
The new module/test and atomic helper pass the format check.

Context7 Python 3.14 subprocess documentation was consulted before introducing
new stdlib process/context APIs, including communicate-timeout kill/drain and
wait semantics.

## Limits and concerns

- This is direct, explicitly registered media-child ownership, not process-tree
  termination. No process groups, descendants discovery, killall, or GUI-thread
  termination is used. A third-party executable spawning descendants that retain
  its pipes is outside the bounded guarantee; it is not silently force-killed.
- Escalation is bounded before SIGKILL; actual kernel reaping, filesystem I/O, or
  OS process creation cannot be given an absolute hard deadline. Stop never
  reports completion while registered execution is still alive.
- Cancellation is cooperative at Python/native callback boundaries. A currently
  executing Apple Vision/model call must return before its callback unwinds;
  Stop can still terminate its owned ffmpeg immediately. This does not forcibly
  interrupt native in-process OCR/ASR/model computation.
- Atomic publication is checked at its safe commit boundary. An atomic rename
  already entered before Stop may finish; complete earlier artifacts are retained.
  Work interrupted at the tested frame boundary cannot publish a successful cache.
- Tests use real short local Python subprocesses and offscreen Qt, not APIs,
  models, or long renders. No live-user OCR process was signalled and no claim of
  real-material OCR or visible native-OS acceptance is made.
- Broader Fluent native activated-OS acceptance remains OPEN and is not closed by
  this bugfix or by the offscreen suite.

## Follow-up: review I1 and M1 (base `03da699`)

Read `.superpowers/gui-media-stop-review.md` in full. Its I1 reproduction is
confirmed: the earlier identity-only guard does **not** protect an awaited child.
The earlier report's single-delivery claim was limited to the direct root test
and must not be interpreted as covering nested `run_script` reviewer cleanup.

### I1 — cancellation at the recipient task

The queued root `Task.cancel()` propagates to whatever child/future the root is
awaiting. A synchronous checkpoint recorded the child in `_delivered`, but the
root was not in that set; root cancellation therefore interrupted the child's
already-running asynchronous `finally` a second time.

The fix installs a small `asyncio.Task` subclass through the documented task
factory on the GUI worker's **fresh, private asyncio loop**. Its `cancel()` refuses
reinjection only when that recipient has already received this scope's checkpoint
cancellation. The root still receives normal cancellation; if its child refuses
the duplicate request, the root waits for child cleanup and then unwinds. The guard
therefore also works through nested awaits and `gather`, rather than relying on a
root/child identity match or suppressing cancellation for the entire scope.
Tasks without checkpoint delivery retain normal `Task.cancel()` semantics.
All task-constructor kwargs are forwarded. No private asyncio waiter traversal,
global task discovery, shielding of unfinished work, or protected pipeline/config
file changes are involved. The factory remains active through `asyncio.run`'s
shutdown so already-delivered background cleanup is not interrupted then either.

New evidence:

- Two-level nested tasks using real blocking media, via direct await and gather,
  keep their gated async cleanup alive after Stop. The child is reaped, but neither
  stopped nor finished is emitted until the cleanup gate is released.
- A real `PipelineController` executes unchanged `pipeline.run_pipeline` and its
  actual awaited `run_script` task. Real input JSON is loaded; only provider
  construction and the external generator are replaced. Generation completes a
  short real-media child and then pauses synchronously. After Stop/release,
  unchanged `write_usage` reaches the atomic checkpoint in `run_script`'s finally;
  its nested owned-reviewer `aclose` is gated and completes. The controller remains
  running/pending and rejects a second submission until worker finished. Main
  provider close completes afterward; only stopped/worker_finished are emitted.
  At the stopped signal itself both closes are complete but a second controller
  still cannot reserve the lock; reservation succeeds only after worker_finished.
  Previous script/usage bytes survive and no usage `.part` remains. The real shared
  lock can be reserved after finished.
- Ordinary async-only nested awaits, gather, and TaskGroup still cancel and finish
  their async finally. A separate regression gives a background media task delivered
  cancellation while the root awaits an async sibling: that sibling **still** gets
  cancelled immediately. Background cleanup completes before worker finished. This
  rules out the unsafe alternative of skipping root cancellation whenever any task
  in the scope has received a checkpoint.
- Existing pre-stop/no-launch, atomic publication, unrelated-worker isolation,
  executor media, stubborn-child, and repeated-Stop regressions continue to pass.

### M1 — failure-safe exact-resource teardown

The test-only `OwnedMediaWork` fixture installs teardown before **every** worker
startup and initial PID/callback wait. It records finished events before submission,
registers controller stop/finished ownership before start, retains real `Popen`
handles for explicitly registered fixture executables independently of successful
PID-file assertions, and registers every release gate before use.

Its context manager's finally releases gates, requests Stop on only its retained
unfinished workers/controllers, and terminates/kills/reaps only exact fixture child
handles. It refreshes its own handle registry to catch an already-entered launch,
processes Qt events for those workers' completion, and uses a five-second teardown
deadline. No global pool wait, process discovery, user-process signalling, or broad
process cleanup occurs. A regression deliberately raises a simulated startup
assertion while a real raw-frame callback is gated, then verifies the finally
released the gate, reaped the exact child, and waited for cleanup and finished.

### RED / GREEN and checks

Before production changes, both nested-task cases and the actual reviewer-close
case failed for the expected I1 reason. Teardown's deliberate-failure case passed:

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_media_stop.py -q -k 'nested_media_task or actual_pipeline_reviewer or failure_safe_teardown'
1 passed, 3 failed in 5.09s
test_nested_media_task_cleanup_is_not_cancelled_again[task]
  assert not ['stopped', 'finished']
test_nested_media_task_cleanup_is_not_cancelled_again[gather]
  assert not ['stopped', 'finished']
test_actual_pipeline_reviewer_close_finishes_before_controller_unlock
  assert not ['stopped', 'worker_finished']
```

GREEN after recipient-task cancellation protection:

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_media_stop.py tests/test_gui_pipeline_worker.py -q
36 passed in 20.05s
```

Final covering suites, including the additional ordinary-async/sibling controls
and protected-file tests (read/executed, not edited):

```text
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_media_stop.py tests/test_gui_pipeline_worker.py tests/test_gui_pipeline_controller.py tests/test_render_ffmpeg.py tests/test_atomic.py tests/test_ocr.py tests/test_pipeline.py -q
540 passed, 1 skipped in 28.76s
QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q
4692 passed, 62 skipped in 74.83s
```

Ruff lint on changed Python files and `git diff --check` pass. New/modified
`media_cancel.py` and the regression test file pass Ruff formatting; the existing
whole-file formatting limitation for `pipeline_worker.py` remains unchanged.
Context7 Python 3.14 docs were consulted for the new Task/task-factory APIs before
implementation. No API/model calls or existing live tasks were used in testing.

### Follow-up limits

The approved direct-media ownership, native callback/commit-boundary limits, and
broader Fluent native activated-OS acceptance **OPEN** status remain unchanged.
The descendant guard covers tasks created through the worker loop's standard
factory (`create_task`, `ensure_future`, gather, TaskGroup), not third-party code
that deliberately bypasses/replaces that factory or manually creates other loops.
Cancellation remains cooperative during async cleanup: this fix waits for cleanup
to complete rather than timing it out and falsely reporting stopped. The test
teardown's bound applies to controlled local fixtures, not uninterruptible kernel
operations or arbitrary external native cleanup.
