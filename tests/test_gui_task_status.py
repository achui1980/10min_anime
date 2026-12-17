import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel

from tenmin.gui.run_state import RunContext, RunState


def make_panel(qtbot):
    from tenmin.gui.widgets.task_status import TaskStatusPanel

    panel = TaskStatusPanel()
    qtbot.addWidget(panel)
    return panel


def test_status_is_bound_to_context_and_displays_completed_count(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "长中文番剧 A", 10, ("voice",)))
    state.stage_started("voice")
    state.substep("voice", 3, 8, "刚完成的配音段")
    panel.render(state)
    assert "长中文番剧 A" in panel.identity_label.text()
    assert "10" in panel.identity_label.text()
    assert "进行中" in panel.stage_labels["voice"].text()
    assert panel.detail_label.text() == "已完成 3/8 · 刚完成的配音段"
    with qtbot.waitSignal(panel.log_requested) as emitted:
        panel.log_button.click()
    assert emitted.args == [tmp_path / "gui.log"]


def test_status_initial_idle_has_no_rows_or_log_intent(qtbot):
    panel = make_panel(qtbot)
    assert "等待开始" in panel.summary_label.text()
    assert "尚无任务" in panel.identity_label.text()
    assert not panel.stage_labels
    assert not panel.log_button.isEnabled()
    assert panel.cleanup_label.isHidden()
    assert not panel.detail_label.text()


@pytest.mark.parametrize("stages, count", [
    (("ingest", "translate", "signals", "script", "docgen", "voice", "timeline",
      "audio", "render"), 9),
    (("ingest", "translate", "signals", "script", "docgen", "voice", "timeline",
      "audio", "render", "check"), 10),
    (("check",), 1),
])
def test_status_only_shows_run_scope(qtbot, tmp_path, stages, count):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 2, stages))
    panel.render(state)
    assert len(panel.stage_labels) == count
    assert tuple(panel.stage_labels) == stages
    assert all("尚未开始" in row.text() for row in panel.stage_labels.values())
    if "check" not in stages:
        state.stage_skipped("check")
        panel.render(state)
        assert "check" not in panel.stage_labels


def test_status_rows_keep_independent_event_states_and_markers(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(
        tmp_path / "project.yaml", "番剧", 2, ("ingest", "translate", "signals"),
    ))
    state.stage_done("ingest")
    state.stage_skipped("translate")
    state.stage_started("signals")
    panel.render(state)
    assert "✓" in panel.stage_labels["ingest"].text()
    assert "提取对白 · 已完成" in panel.stage_labels["ingest"].text()
    assert "↻" in panel.stage_labels["translate"].text()
    assert "翻译对白 · 已复用" in panel.stage_labels["translate"].text()
    assert "●" in panel.stage_labels["signals"].text()
    assert "分析素材 · 进行中" in panel.stage_labels["signals"].text()


@pytest.mark.parametrize("total", [0, -1])
def test_status_zero_total_and_hidden_check_do_not_invent_progress(qtbot, tmp_path, total):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 2, ("voice",)))
    state.substep("voice", 3, total, "等待模型响应")
    state.substep("check", 1, 1, "不应显示的检查")
    panel.render(state)
    assert panel.detail_label.text() == "等待模型响应"


@pytest.mark.parametrize("empty_total", [0, -1])
@pytest.mark.parametrize("current,total,label,expected", [
    (0, 0, "等待模型返回", "等待模型返回"),
    (3, 8, "第三段完成", "已完成 3/8 · 第三段完成"),
    (3, 8, "", "已完成 3/8"),
])
def test_panel_keeps_same_stage_meaningful_detail_after_empty_substep(
    qtbot, tmp_path, current, total, label, expected, empty_total,
):
    panel = make_panel(qtbot)
    state = RunState()
    context = RunContext(tmp_path / "project.yaml", "番剧", 2, ("script",))
    state.begin(context)
    state.substep("script", current, total, label)
    panel.render(state)
    assert panel.detail_label.text() == expected

    state.substep("script", 0, empty_total, "")
    panel.render(state)
    assert panel.detail_label.text() == expected

    state.substep("check", 1, 2, "隐藏")
    panel.render(state)
    assert panel.detail_label.text() == expected
    assert tuple(panel.stage_labels) == ("script",)

    state.begin(context)
    panel.render(state)
    assert panel.detail_label.text() == ""


@pytest.mark.parametrize("result, kwargs, expected", [
    ("success", {}, "制作成功"),
    ("success", {"warnings": ("提示",)}, "有警告"),
    ("success", {"check_succeeded": False}, "检查未成功"),
    ("failed", {"message": "网络失败 <detail>"}, "制作失败"),
    ("stopped", {}, "已停止"),
])
def test_terminal_summary_cleanup_and_stage_result(qtbot, tmp_path, result, kwargs, expected):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(
        tmp_path / "project.yaml", "很长的中文番剧名" * 10, 10, ("render", "check"),
    ))
    state.stage_started("render")
    state.finish(result=result, **kwargs)
    state.set_cleanup(True)
    panel.render(state)
    assert expected in panel.summary_label.text()
    assert not panel.cleanup_label.isHidden()
    assert "清理中" in panel.cleanup_label.text()
    assert panel.identity_label.wordWrap()
    assert "很长的中文番剧名" * 10 in panel.identity_label.toolTip()
    assert panel.summary_label.wordWrap()
    assert panel.summary_label.textFormat() == Qt.TextFormat.PlainText
    assert panel.summary_label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
    if result == "failed":
        assert "网络失败 <detail>" in panel.summary_label.text()
        assert "失败" in panel.stage_labels["render"].text()
        assert "尚未开始" in panel.stage_labels["check"].text()
    if expected == "检查未成功":
        assert "检查未成功" in panel.stage_labels["check"].text()
    if result == "stopped":
        assert "■" in panel.stage_labels["render"].text()
        assert "已停止" in panel.stage_labels["render"].text()
    if result == "success" and expected != "检查未成功":
        assert "进行中" in panel.stage_labels["render"].text()
        assert "尚未开始" in panel.stage_labels["check"].text()
    state.set_cleanup(False)
    panel.render(state)
    assert panel.cleanup_label.isHidden()


def test_stop_request_and_new_run_clear_old_error_rows_detail_and_log(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "old" / "project.yaml", "旧番剧", 2, ("voice", "render")))
    state.stage_started("voice")
    state.substep("voice", 2, 4, "旧配音")
    state.request_stop()
    panel.render(state)
    assert "正在停止" in panel.summary_label.text()
    assert "进行中" in panel.stage_labels["voice"].text()
    state.finish(result="failed", message="旧错误")
    state.set_cleanup(True)
    panel.render(state)
    state.begin(RunContext(tmp_path / "new" / "project.yaml", "新番剧", 3, ("check",)))
    panel.render(state)
    assert tuple(panel.stage_labels) == ("check",)
    assert not panel.detail_label.text()
    assert panel.cleanup_label.isHidden()
    assert "旧" not in " ".join(label.text() for label in panel.findChildren(QLabel))
    with qtbot.waitSignal(panel.log_requested) as emitted:
        panel.log_button.click()
    assert emitted.args == [tmp_path / "new" / "gui.log"]
    panel.render(RunState())
    assert not panel.stage_labels
    assert not panel.log_button.isEnabled()


def test_initialization_failure_does_not_invent_a_failed_stage(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 1, ("voice",)))
    state.finish(result="failed", message="初始化失败")
    panel.render(state)
    assert "初始化失败" in panel.summary_label.text()
    assert "尚未开始" in panel.stage_labels["voice"].text()


def test_latest_visible_detail_follows_events_not_stage_order(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 1, ("ingest", "voice")))
    state.substep("voice", 3, 8, "较早的配音")
    state.substep("ingest", 0, 0, "最新对白事件")
    state.substep("check", 1, 1, "隐藏检查事件")
    panel.render(state)
    assert panel.detail_label.text() == "最新对白事件"


def test_status_theme_updates_only_local_state_and_reuses_rows(qtbot, tmp_path, monkeypatch):
    from tenmin.gui.theme import apply_workbench_theme

    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 1, ("voice",)))
    panel.render(state)
    apply_workbench_theme(panel)
    row = panel.stage_labels["voice"]

    def no_window_restyle(*_args):
        pytest.fail("a state event reapplied the window stylesheet")

    monkeypatch.setattr(panel, "setStyleSheet", no_window_restyle)
    apply_workbench_theme(panel)
    state.stage_started("voice")
    panel.render(state)
    assert panel.stage_labels["voice"] is row
    assert row.property("status") == "running"
    state.stage_done("voice")
    panel.render(state)
    assert row.property("status") == "completed"
    assert "已完成" in row.text()


def test_inline_live_history_and_collapsed_stages_do_not_duplicate_on_render(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 2,
                           ("ingest", "signals", "script")))
    state.stage_done("ingest")
    state.stage_done("signals")
    state.substep("script", 0, 0,
                  "character_graph subject=624085 stage=normalize attempt=2/2")
    panel.render(state)
    assert "正在整理人物图谱" in panel.operation_label.text()
    assert "第 2/2 次尝试" in panel.operation_label.text()
    assert "尚未开始" in panel.stage_labels["script"].text()
    assert panel.stage_container.isHidden()
    assert not panel.stages_button.isChecked()
    assert panel.live_text.isReadOnly()
    assert panel.live_text.toPlainText().splitlines() == state.history
    panel.live_text.selectAll()
    selected = panel.live_text.textCursor().selectedText()
    panel.render(state)
    panel.render(state)
    assert panel.live_text.textCursor().selectedText() == selected
    assert len(state.history) == 4
    panel.stages_button.click()
    assert not panel.stage_container.isHidden()
    state.stage_started("script")
    panel.render(state)
    assert panel.detail_label.text() == ""
    assert panel.operation_label.text() == "正在编写解说"
    assert panel.live_text.toPlainText().splitlines()[-1] == "开始阶段：编写解说"
    assert panel.live_text.textCursor().atEnd()


def test_inline_history_retains_terminal_error_and_resets_on_begin(qtbot, tmp_path):
    panel = make_panel(qtbot)
    state = RunState()
    context = RunContext(tmp_path / "project.yaml", "番剧", 2, ("script",))
    state.begin(context)
    state.substep("script", 0, 0, "等待模型")
    state.finish(result="failed", message="网络错误 <detail>")
    panel.render(state)
    before = panel.live_text.toPlainText()
    state.set_cleanup(True)
    panel.render(state)
    assert panel.live_text.toPlainText() == before
    assert "等待模型" in before and "网络错误 <detail>" in before
    assert "网络错误 <detail>" in panel.operation_label.text()
    state.begin(context)
    panel.render(state)
    assert panel.live_text.toPlainText() == "开始制作"
    assert panel.operation_label.text() == "等待执行事件"


def test_inline_history_is_bounded_and_scrolls_to_latest_factual_count(qtbot, tmp_path):
    panel = make_panel(qtbot)
    panel.resize(400, 500)
    panel.show()
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 2, ("voice",)))
    for current in range(1, 206):
        state.substep("voice", current, 205, f"配音段 {current}")
        panel.render(state)
    qtbot.wait(10)
    lines = panel.live_text.toPlainText().splitlines()
    assert len(lines) == 200
    assert lines[0] == "进度 6/205 · 配音段 6"
    assert lines[-1] == "进度 205/205 · 配音段 205"
    assert panel.operation_label.text() == lines[-1]
    assert panel.detail_label.text() == "已完成 205/205 · 配音段 205"
    assert "尚未开始" in panel.stage_labels["voice"].text()
    scroll = panel.live_text.verticalScrollBar()
    assert scroll.maximum() > 0
    assert scroll.value() == scroll.maximum()


def test_script_round_start_is_neutral_in_operation_and_record_not_secondary_detail(
    qtbot, tmp_path,
):
    panel = make_panel(qtbot)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "番剧", 2, ("script",)))
    state.stage_started("script")
    total_rounds = 6
    state.substep("script", 1, total_rounds, "生成初稿")
    panel.render(state)
    assert panel.operation_label.text() == "进度 1/6 · 生成初稿"
    assert panel.live_text.toPlainText().splitlines()[-1] == "进度 1/6 · 生成初稿"
    assert "完成" not in panel.operation_label.text()
    assert panel.detail_label.text() == "已完成 1/6 · 生成初稿"
    assert "进行中" in panel.stage_labels["script"].text()
