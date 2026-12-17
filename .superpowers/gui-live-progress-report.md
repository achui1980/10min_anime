# GUI live-progress implementation report

## Outcome and scope

Implemented the approved bounded improvement on `feat/gui-fluent-controls`, starting from `d464540`, exclusively in `/Users/portz/.local/share/opencode/worktree/8f6b3f/gui-fluent-controls`.

- Prominent `当前操作 · CURRENT OPERATION` with human-readable observed operation.
- Inline read-only, selectable, auto-scrolling execution record, retaining the latest 200 events in memory.
- Stage list is secondary, collapsed initially, and expandable; pending now reads `尚未开始`.
- Existing raw detail and `查看运行日志` entry remain available.
- No controller, pipeline, CLI, config, services, disk log writer, resource/lock lifecycle, or business behavior was modified. No subagents, merge, push, original checkout edits, historical plan/spec edits, or old SDD workspace changes.

## Grounding and design

Read `gui/run_state.py`, `gui/widgets/task_status.py`, `gui/widgets/log_panel.py`, the `MainWindow` handlers, and actual character-graph producers before implementation.

Actual evidence:

- `character_graph/sources.py:259-260` emits `character_graph subject=<id> stage=<stage> character=<id-or-None> attempt=<current>/<total>`.
- `sources.py:280-295` supplies fetch stages `list`, `detail`, and `relations`.
- `character_graph/normalize.py:40-41` emits `stage=normalize attempt=1/2` or `2/2`; lines 58-59 add `code=<code>` on failure.
- `character_graph/service.py:116,151-152` supplies the `sources` fallback context and preserves diagnostic code/fallback text, including factory failures before any complete call.
- `gui/main_window.py:599-644` already forwards owned stage/substep events to `RunState`; `_prepared` alone begins an accepted context. `_owns_task` uses identity rather than currently selected project.

The screenshot event therefore becomes:

```text
正在整理人物图谱 · 条目 624085 · 第 2/2 次尝试
```

No `script_start` is synthesized: the `script` row remains pending. No percentage, guessed transition, timer, estimated progress, or extra service call was added.

`RunState` owns a pure chronological presentation history and current-operation string, with compatible default fields. The parser recognizes only the actual known graph grammar; unknown/malformed stages/messages are returned verbatim. Subject/character/attempt counts and diagnostic/fallback suffixes remain visible. Raw `StageState.detail` is not translated or discarded.

The record is trimmed to 200 events after every append. Only `begin(accepted_context)` resets it. Cleanup/repaint/project navigation do not append or reset. Existing guards ignore hidden stages and events outside an active run. Terminal result/error/warning records remain available until another accepted run. Stop request is idempotent in the record. Stage start clears displayed stale substep detail and that stage's old counts/detail. Empty substeps without a positive total are ignored; count-only updates retain meaningful existing text.

`TaskStatusPanel` projects history without adding events or writing files. On unchanged history it leaves the editor untouched, preserving selection. New records move the cursor to the end and explicitly set the vertical scrollbar to maximum. It bounds by events rather than editor blocks, so multiline error records remain intact. Existing `stage_labels`, identity, summary, cleanup, raw-detail, and log-signal contracts are retained.

## TDD evidence

Loaded `test-driven-development` and its `writing-good-tests.md` reference before tests/implementation.

### Initial RED

Command (bare project pytest, no RTK prefix):

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_task_status.py -q
```

Result: **44 passed, 22 failed**, exit 1. Expected failures identified absent `current_operation`/`history`, absent inline/collapsible widgets, and the intentional pending-label change. Existing detail/row invariants were kept; only old `等待中` expectations were changed to `尚未开始`.

### Initial GREEN

After implementation, the same focused command returned **66 passed**, exit 0.

Added real `MainWindow`/worker-signal integration coverage for the screenshot flow before script start, cross-project identity, rejected submissions, hidden/empty events, terminal retention, cleanup, and accepted-run reset. Disk log assertion independently verifies the original raw graph event appears exactly once and is not rewritten in Chinese.

### Additional scrolling RED/GREEN

A stronger visible-widget test filled 205 count records and asserted the oldest records are removed, latest count remains factual, the stage remains pending without a start event, and the scrollbar reaches its absolute bottom.

RED GUI suite: **273 passed, 1 failed**, exit 1; observed scrollbar `value=185`, `maximum=186`. Cursor-at-end alone did not meet the bottom-scroll contract. Consulted official Qt for Python documentation through Context7 before using the added scrollbar API, then implemented explicit `setValue(maximum())` without weakening the test.

Final GUI GREEN: **274 passed**, exit 0.

### Covered behavior

- Ordered screenshot flow: completed ingest/signals, pending script, graph normalization attempt 2/2.
- Known list/detail/relations/normalize/source fallback formats, code/fallback suffixes, malformed/unknown verbatim messages.
- Actual positive current/total counts; unknown totals do not manufacture percentages.
- Empty repeated substeps preserve meaningful detail; count-only updates retain text.
- Stage start clears stale prior detail; no invented row completion/start.
- Bounded history and widget output; selection and repeated repaint do not duplicate/reset records.
- Absolute bottom auto-scroll on new records.
- Hidden check events and terminal late events ignored.
- Failure before first stage, error text including markup-like characters/multiline text, stop, success, warnings, check-incomplete.
- Project switch/clear/rejected start preserve identity/history; accepted start, even same context values, resets.
- Existing raw log remains once-per-event at the correct project path.

## Final verification

All commands ran in the requested worktree.

| Verification | Result |
| --- | --- |
| `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui*.py -q` | **274 passed** in 11.47s, exit 0 |
| `QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q` | **4,654 passed, 62 skipped** in 56.24s, exit 0 |
| `rtk proxy uv run ruff check src/tenmin/gui tests/test_gui*.py` | All checks passed, exit 0 |
| `rtk git diff --check` | Clean, exit 0 |
| Branch/base check | `feat/gui-fluent-controls`, original HEAD `d464540` |

The full suite was rerun after the explicit scrollbar fix. Earlier full verification (before that fix and the additional scrolling test) was 4,653 passed/62 skipped; the final numbers above supersede it.

## Native capture

Consulted official Qt for Python docs through Context7 for `QWidget.grab()` / `QPixmap.save()` before the capture script. Captured a real `TaskStatusPanel` with `QT_QPA_PLATFORM=cocoa`, using `QWidget.grab()` without showing/focusing a window. No live provider, paid API, network fetch, or media pipeline ran.

Evidence: [`gui-live-progress-native.png`](gui-live-progress-native.png). Inspected the image: operation/retry text is prominent, record order is visible, stage list is collapsed, raw secondary detail and log entry remain. The capture is the graph-normalization scenario at a 420×650 logical widget size (retina PNG 840×1300).

Capture emitted the existing missing `Segoe UI` font-alias warning and QFluentWidgets promotional notice; capture/save succeeded. No theme/font migration was redone.

## Concerns and limitations

- No blocking concern found in scoped implementation or verification.
- This is presentation acceptance, not new end-to-end character-graph/provider effectiveness validation. No live model requests were made.
- Native Cocoa capture verifies this widget/scenario, not a full interactive macOS window session, every screen/DPI/layout, or every long unknown-message case. Automated full GUI coverage ran offscreen.
- The 62 skipped full-suite tests remain skips; this does not claim external API/optional-extra/real-media acceptance.
- History is intentionally bounded by event count, not bytes, so exceptionally large individual unknown/error messages are retained verbatim rather than silently truncated. Older events roll out; the unchanged disk log is the complete raw record.
- History follows observed arrival order (including concurrent graph-fetch requests); it does not imply causal completion or synthesize timestamps/transitions.
- The editor rewrites at most 200 retained events on actual content changes; repaint leaves selection intact. New events intentionally resume bottom scrolling.
- Stage-collapse defaults apply at widget construction; an explicit user's expand/collapse choice is retained across renders/runs.

## P2 follow-up — neutral observed-count wording

Read the complete `.superpowers/gui-live-progress-review.md` and this report. Verified the finding against `src/tenmin/script/single.py:363-385`: `total_rounds` is an upper bound on possible model-call rounds, `report_step` increments/emits the round index at its start, and `draft` emits `生成初稿` before awaiting `provider.complete`. A positive count is therefore not a universal completion contract.

### Scoped correction

- Changed only the new `RunState` operation/history count prefix from `已完成 n/m` to neutral `进度 n/m`, with a comment explaining start-count producers. No percent or completion inference is added.
- Added state and widget regressions using the actual event shape `substep("script", 1, total_rounds, "生成初稿")`, with a representative upper bound of 6. They assert `进度 1/6 · 生成初稿`, no completion wording in the prominent operation, retained running status/raw counts/detail, and retained neutral history when the initial request fails.
- Updated the prior new incorrect operation/history expectations, including count-only updates and the bounded voice record. Voice numeric counts remain exactly 6/205 and 205/205; the existing secondary detail still asserts `已完成 205/205 · 配音段 205`.
- The widget regression explicitly retains the pre-existing secondary script detail `已完成 1/6 · 生成初稿`; changing that unrelated historical presentation is outside this correction.
- Producers, controller, pipeline, widget implementation, raw events/disk log writer, and lifecycle are unchanged. Existing review files are untouched and unstaged. No subagents, merge/push, original checkout edits, or old SDD workspace changes.

### RED command and complete captured pytest output

Tests and corrected expectations were written before the production change. Ran bare project pytest:

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_task_status.py -q
```

```text
.......................................FF..............................F [ 98%]
F                                                                        [100%]
=================================== FAILURES ===================================
___ test_empty_count_substep_keeps_text_but_stage_start_clears_stale_detail ____
tests/test_gui_run_state.py:263: in test_empty_count_substep_keeps_text_but_stage_start_clears_stale_detail
    assert state.current_operation == "进度 1/3 · 等待模型"
E   AssertionError: assert '已完成 1/3 · 等待模型' == '进度 1/3 · 等待模型'
E
E     - 进度 1/3 · 等待模型
E     ? ^^
E     + 已完成 1/3 · 等待模型
E     ? ^^^
______ test_script_draft_round_start_count_does_not_claim_completed_work _______
tests/test_gui_run_state.py:279: in test_script_draft_round_start_count_does_not_claim_completed_work
    assert state.current_operation == "进度 1/6 · 生成初稿"
E   AssertionError: assert '已完成 1/6 · 生成初稿' == '进度 1/6 · 生成初稿'
E
E     - 进度 1/6 · 生成初稿
E     ? ^^
E     + 已完成 1/6 · 生成初稿
E     ? ^^^
______ test_inline_history_is_bounded_and_scrolls_to_latest_factual_count ______
tests/test_gui_task_status.py:303: in test_inline_history_is_bounded_and_scrolls_to_latest_factual_count
    assert lines[0] == "进度 6/205 · 配音段 6"
E   AssertionError: assert '已完成 6/205 · 配音段 6' == '进度 6/205 · 配音段 6'
E
E     - 进度 6/205 · 配音段 6
E     ? ^^
E     + 已完成 6/205 · 配音段 6
E     ? ^^^
----------------------------- Captured Qt messages -----------------------------
QtWarningMsg: This plugin does not support propagateSizeHints()
_ test_script_round_start_is_neutral_in_operation_and_record_not_secondary_detail _
tests/test_gui_task_status.py:321: in test_script_round_start_is_neutral_in_operation_and_record_not_secondary_detail
    assert panel.operation_label.text() == "进度 1/6 · 生成初稿"
E   AssertionError: assert '已完成 1/6 · 生成初稿' == '进度 1/6 · 生成初稿'
E
E     - 进度 1/6 · 生成初稿
E     ? ^^
E     + 已完成 1/6 · 生成初稿
E     ? ^^^
4 failed, 69 passed in 1.27s
```

Exit **1**. All four failures demonstrate the incorrect completion prefix, not setup errors. The Qt size-hints warning is an offscreen-platform limitation.

### GREEN and verification commands/output

After the minimal production correction, covering tests including `MainWindow` forwarding/raw-log preservation passed:

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_task_status.py tests/test_gui_production.py -q
```

```text
Pytest: 114 passed in 7.48s
```

Exit **0**. Initial Ruff caught an overlong new test signature (E501, 101 > 100); wrapped the signature without changing assertions. Final commands and returned outputs:

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_task_status.py -q
```

```text
Pytest: 73 passed in 3.10s
```

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui*.py -q
```

```text
Pytest: 276 passed in 11.59s
```

```bash
rtk proxy uv run ruff check src/tenmin/gui tests/test_gui*.py
```

```text
All checks passed!
```

```bash
rtk git diff --check
```

Output: **none**, exit **0**. All final test/lint commands exited **0**. Commands ran only in the requested worktree. The earlier full-suite results above apply to the initial implementation; the full non-GUI suite and native capture were not rerun for this one-line presentation correction, as the follow-up requests covering tests and the GUI suite. No live model/API call was used.

### Remaining concerns

P2's new operation/history completion assertion is removed. No blocking concern remains within this correction. The deliberately untouched pre-existing secondary detail still uses `已完成`, including script round-start counts; this is explicitly outside the requested change. Native/full-window and optional integration limitations from the initial report remain unchanged.
