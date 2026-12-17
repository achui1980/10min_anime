from dataclasses import FrozenInstanceError, asdict
from pathlib import Path

import pytest

from tenmin.gui.run_state import STAGE_LABELS, RunContext, RunState, StageState


def test_out_of_order_events_do_not_invent_completion():
    state = RunState()
    state.begin(RunContext(Path("a/project.yaml"), "番剧 A", 10,
                           ("ingest", "translate", "signals", "script")))
    state.stage_done("signals")
    state.stage_skipped("ingest")
    state.stage_started("script")
    state.substep("script", 0, 0, "等待模型返回")
    state.stage_skipped("check")
    assert state.stages["translate"].status == "pending"
    assert state.stages["signals"].status == "completed"
    assert state.stages["ingest"].status == "reused"
    assert state.stages["script"].detail == "等待模型返回"
    assert "check" not in state.stages


def test_success_does_not_turn_unobserved_stages_green():
    state = RunState()
    state.begin(RunContext(Path("a/project.yaml"), "A", 10, ("voice", "render")))
    state.stage_done("render")
    state.finish(result="success")
    assert state.phase == "success"
    assert state.stages["voice"].status == "pending"


def test_new_context_resets_error_substep_and_cleanup():
    state = RunState()
    context = RunContext(Path("a/project.yaml"), "A", 10, ("voice",))
    state.begin(context)
    state.stage_started("voice")
    state.substep("voice", 3, 8, "上一段")
    state.finish(result="failed", message="连接失败")
    state.set_cleanup(True)
    state.begin(RunContext(Path("b/project.yaml"), "B", 2, ("render",)))
    assert state.context.show == "B"
    assert state.message == ""
    assert not state.cleanup_pending
    assert list(state.stages) == ["render"]
    assert state.stages["render"].status == "pending"
    assert state.detail_stage is None
    assert state.phase == "running"
    assert state.stages["render"] == StageState()


def test_initial_state_and_frozen_context():
    state = RunState()
    assert state.context is None and state.stages == {}
    assert state.phase == "idle" and state.message == ""
    assert not state.cleanup_pending and state.detail_stage is None
    context = RunContext(Path("project.yaml"), "A", 2, ("voice",))
    with pytest.raises(FrozenInstanceError):
        context.episode = 3


def test_stage_labels_match_workbench_vocabulary():
    assert STAGE_LABELS == {
        "ingest": "提取对白", "translate": "翻译对白", "signals": "分析素材",
        "script": "编写解说", "docgen": "生成文档", "voice": "合成配音",
        "timeline": "编排时间轴", "audio": "混合音频", "render": "渲染成片",
        "check": "检查成片",
    }


def test_substeps_retain_counts_without_promoting_rows_and_track_latest_detail():
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("voice", "render")))
    state.substep("voice", 3, 8, "第三段完成")
    assert state.stages["voice"] == StageState("pending", 3, 8, "第三段完成")
    assert state.stages["render"] == StageState()
    assert state.detail_stage == "voice"
    state.substep("check", 1, 2, "隐藏")
    state.substep("render", 0, 0, "")
    assert state.detail_stage == "voice"
    state.substep("render", 0, 4, "")
    assert state.detail_stage == "render"
    state.substep("voice", 0, 0, "等待")
    assert state.detail_stage == "voice"


@pytest.mark.parametrize("empty_total", [0, -1])
@pytest.mark.parametrize("current,total,label", [
    (0, 0, "等待模型返回"),
    (3, 8, "第三段完成"),
    (3, 8, ""),
])
def test_same_stage_empty_substep_preserves_meaningful_detail(current, total, label, empty_total):
    state = RunState()
    context = RunContext(Path("project.yaml"), "A", 2, ("script",))
    state.begin(context)
    state.substep("script", current, total, label)
    state.substep("script", 0, empty_total, "")
    assert state.detail_stage == "script"
    assert state.stages["script"] == StageState("pending", current, total, label)

    state.substep("check", 1, 2, "隐藏")
    assert list(state.stages) == ["script"]
    assert state.detail_stage == "script"
    assert state.stages["script"] == StageState("pending", current, total, label)

    state.begin(context)
    assert state.detail_stage is None
    assert state.stages["script"] == StageState()


@pytest.mark.parametrize("result,active_status", [("failed", "failed"), ("stopped", "stopped")])
def test_failure_and_stop_only_change_active_rows(result, active_status):
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2,
                           ("ingest", "translate", "script", "voice", "render")))
    state.stage_done("ingest")
    state.stage_skipped("translate")
    state.stage_started("script")
    state.stage_started("voice")
    state.request_stop()
    assert state.phase == "stopping"
    assert state.stages["voice"].status == "running"
    state.finish(result=result, message="摘要")
    assert state.phase == result and state.message == "摘要"
    assert [row.status for row in state.stages.values()] == [
        "completed", "reused", active_status, active_status, "pending",
    ]


def test_failure_before_first_stage_does_not_guess_failed_row():
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("script",)))
    state.finish(result="failed", message="缺少密钥")
    assert state.phase == "failed" and state.message == "缺少密钥"
    assert state.stages["script"].status == "pending"


@pytest.mark.parametrize(
    "visible,warnings,check_succeeded,phase,check_status",
    [
        (True, (), True, "success", "completed"),
        (True, ("警告",), True, "warnings", "completed"),
        (True, (), False, "check_incomplete", "check_incomplete"),
        (True, ("检查失败",), False, "check_incomplete", "check_incomplete"),
        (False, (), False, "success", None),
        (False, ("警告",), False, "warnings", None),
    ],
)
def test_success_classification_uses_current_run_check_evidence(
    visible, warnings, check_succeeded, phase, check_status
):
    state = RunState()
    stages = ("render", "check") if visible else ("render",)
    state.begin(RunContext(Path("project.yaml"), "A", 2, stages))
    state.stage_done("check")
    state.finish(result="success", warnings=warnings, check_succeeded=check_succeeded)
    assert state.phase == phase
    assert state.stages["render"].status == "pending"
    if visible:
        assert state.stages["check"].status == check_status
    else:
        assert "check" not in state.stages


@pytest.mark.parametrize(
    "phase", ["idle", "success", "warnings", "check_incomplete", "failed", "stopped"],
)
def test_events_are_ignored_outside_active_run_but_cleanup_is_independent(phase):
    state = RunState()
    if phase != "idle":
        state.begin(RunContext(Path("project.yaml"), "A", 2, ("voice", "check")))
        state.stage_started("voice")
        state.substep("voice", 1, 2, "保留")
        state.finish(
            result=phase if phase in ("failed", "stopped") else "success",
            warnings=("警告",) if phase == "warnings" else (),
            check_succeeded=phase != "check_incomplete",
        )
    before = asdict(state)
    state.stage_started("voice")
    state.stage_done("voice")
    state.stage_skipped("voice")
    state.substep("voice", 9, 9, "迟到")
    state.request_stop()
    state.finish(result="failed", message="迟到")
    assert asdict(state) == before
    state.set_cleanup(True)
    assert state.cleanup_pending
    state.set_cleanup(False)
    assert not state.cleanup_pending


def test_hidden_stage_events_and_stop_time_events_use_same_visibility_guard():
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("voice", "render")))
    state.request_stop()
    state.stage_started("voice")
    state.stage_done("render")
    state.stage_started("check")
    state.stage_done("check")
    state.stage_skipped("check")
    state.substep("check", 1, 1, "隐藏")
    assert list(state.stages) == ["voice", "render"]
    assert state.stages["voice"].status == "running"
    assert state.stages["render"].status == "completed"
    assert state.detail_stage is None


def test_screenshot_flow_projects_graph_before_script_start_and_keeps_order():
    state = RunState()
    state.begin(RunContext(Path("a/project.yaml"), "A", 2, ("ingest", "signals", "script")))
    state.stage_done("ingest")
    state.stage_done("signals")
    state.substep("script", 0, 0,
                  "character_graph subject=624085 stage=normalize attempt=2/2")
    assert state.current_operation == "正在整理人物图谱 · 条目 624085 · 第 2/2 次尝试"
    assert state.stages["script"].status == "pending"
    assert state.history == [
        "开始制作", "完成阶段：提取对白", "完成阶段：分析素材",
        "正在整理人物图谱 · 条目 624085 · 第 2/2 次尝试",
    ]


@pytest.mark.parametrize("message,expected", [
    ("character_graph subject=624085 stage=list character=None attempt=1/2",
     "正在获取人物列表 · 条目 624085 · 第 1/2 次尝试"),
    ("character_graph subject=624085 stage=detail character=42 attempt=2/2",
     "正在获取人物资料 · 条目 624085 · 人物 42 · 第 2/2 次尝试"),
    ("character_graph subject=624085 stage=relations character=42 attempt=1/2",
     "正在获取人物关系 · 条目 624085 · 人物 42 · 第 1/2 次尝试"),
    ("character_graph subject=624085 stage=normalize attempt=2/2 code=model_schema",
     "正在整理人物图谱 · 条目 624085 · 第 2/2 次尝试 · code=model_schema"),
    ("character_graph subject=624085 stage=future attempt=1/2",
     "character_graph subject=624085 stage=future attempt=1/2"),
    ("character_graph subject=624085 stage=normalize attempt=2/2 code=model_failure "
     "本次未使用人物图谱，已回退原流程",
     "正在整理人物图谱 · 条目 624085 · 第 2/2 次尝试 · code=model_failure "
     "本次未使用人物图谱，已回退原流程"),
    ("character_graph subject=624085 stage=sources attempt=0/2 code=factory",
     "正在获取人物图谱来源 · 条目 624085 · 第 0/2 次尝试 · code=factory"),
    ("character_graph subject=624085 stage=normalize attempt=bad",
     "character_graph subject=624085 stage=normalize attempt=bad"),
    ("character_graph subject=624085 stage=normalize attempt=1/2 unexpected=field",
     "character_graph subject=624085 stage=normalize attempt=1/2 unexpected=field"),
    ("unknown <message>", "unknown <message>"),
])
def test_current_operation_uses_only_known_graph_events(message, expected):
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("script",)))
    state.substep("script", 0, 0, message)
    assert state.current_operation == expected
    assert state.history[-1] == expected
    assert state.stages["script"].detail == message


def test_empty_count_substep_keeps_text_but_stage_start_clears_stale_detail():
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("script", "voice")))
    state.substep("script", 0, 0, "等待模型")
    state.substep("script", 1, 3, "")
    assert state.current_operation == "进度 1/3 · 等待模型"
    assert state.stages["script"].detail == "等待模型"
    state.stage_started("voice")
    assert state.current_operation == "正在合成配音"
    assert state.detail_stage is None
    state.stage_started("script")
    assert state.stages["script"].detail == ""


def test_script_draft_round_start_count_does_not_claim_completed_work():
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("script",)))
    state.stage_started("script")
    # single.py emits this before awaiting the first draft; 6 is an upper bound.
    total_rounds = 6
    state.substep("script", 1, total_rounds, "生成初稿")
    assert state.current_operation == "进度 1/6 · 生成初稿"
    assert state.history[-1] == "进度 1/6 · 生成初稿"
    assert "完成" not in state.current_operation
    assert state.stages["script"] == StageState("running", 1, 6, "生成初稿")
    state.finish(result="failed", message="初稿请求失败")
    assert state.history[-2:] == ["进度 1/6 · 生成初稿", "制作失败 · 初稿请求失败"]


def test_history_bounded_ignored_events_terminal_and_reset():
    state = RunState()
    context = RunContext(Path("project.yaml"), "A", 2, ("script",))
    state.begin(context)
    for i in range(205):
        state.substep("script", 0, 0, f"事件 {i}")
    assert len(state.history) == 200
    assert state.history[0] == "事件 5"
    before = list(state.history)
    state.substep("script", 0, 0, "")
    state.substep("check", 1, 1, "隐藏")
    state.stage_done("check")
    state.set_cleanup(True)
    assert state.history == before
    state.request_stop()
    state.finish(result="failed", message="网络错误 <detail>\n连接关闭")
    assert state.history[-2:] == ["正在停止", "制作失败 · 网络错误 <detail>\n连接关闭"]
    assert "网络错误" in state.current_operation
    before = list(state.history)
    state.substep("script", 0, 0, "迟到")
    state.finish(result="stopped")
    assert state.history == before
    state.begin(context)
    assert state.history == ["开始制作"]
    assert state.current_operation == "等待执行事件"


@pytest.mark.parametrize("result,kwargs,expected", [
    ("stopped", {}, "已停止"),
    ("success", {}, "制作成功"),
    ("success", {"warnings": ("警告详情",)}, "已完成（有警告）"),
    ("success", {"check_succeeded": False}, "检查未成功"),
])
def test_terminal_history_retains_result_and_warnings(result, kwargs, expected):
    state = RunState()
    state.begin(RunContext(Path("project.yaml"), "A", 2, ("render", "check")))
    state.finish(result=result, **kwargs)
    assert state.current_operation == expected
    assert expected in state.history
    if "warnings" in kwargs:
        assert state.history[-1] == "警告：警告详情"
