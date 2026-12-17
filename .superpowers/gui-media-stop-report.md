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
