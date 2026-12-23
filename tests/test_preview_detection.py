"""片尾下集预告原始字幕锚点检测单元测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tenmin.ingest.preview import (
    detect_preview_range,
    is_in_preview_range,
    parse_episode_numeral,
    round_preview_range,
)
from tenmin.ingest.srt_parser import RawCue
from tenmin.models import DialogueTrack


def test_dialogue_track_preview_range_defaults_none_and_roundtrips():
    legacy = DialogueTrack.model_validate({"episode": 1, "duration": 1425.0})
    assert legacy.preview_range is None

    with_pv = DialogueTrack(episode=1, duration=1425.0, preview_range=(1400.2, 1425.0))
    reloaded = DialogueTrack.model_validate_json(with_pv.model_dump_json())
    assert reloaded.preview_range == (1400.2, 1425.0)



def test_parse_episode_numeral_handles_arabic_and_chinese():
    assert parse_episode_numeral("2") == 2
    assert parse_episode_numeral("11") == 11
    assert parse_episode_numeral("二") == 2
    assert parse_episode_numeral("两") == 2
    assert parse_episode_numeral("十") == 10
    assert parse_episode_numeral("十一") == 11
    assert parse_episode_numeral("二十") == 20
    assert parse_episode_numeral("二十四") == 24
    assert parse_episode_numeral("百") == 100
    assert parse_episode_numeral("一百零八") == 108
    assert parse_episode_numeral("0") is None
    assert parse_episode_numeral("特别篇") is None


def test_explicit_header_preserves_tight_c_part_right_before_it():
    # 模拟《学生会也有洞》E08/E10：C 段末句紧贴「下集預告」前 0.1 秒结束
    cues = [
        RawCue(idx=1, start=1131.0, end=1420.35, text="喂！别跑啊！"),
        RawCue(idx=2, start=1420.44, end=1421.44, text="（下集預告）"),
        RawCue(idx=3, start=1421.50, end=1425.80, text="（第十一話 夏日海洋之旅）"),
    ]
    preview = detect_preview_range(
        cues, duration=1426.0, episode=10, ed_range=(1040.0, 1130.0)
    )
    assert preview == (1420.4, 1426.0)
    assert is_in_preview_range(1131.0, 1420.35, preview) is False
    assert is_in_preview_range(1420.44, 1421.44, preview) is True
    assert is_in_preview_range(1421.50, 1425.80, preview) is True

    # 日文「次回予告」与带本集前缀「第57话 下集问题重重」同样命中且不倒推
    jp_cues = [
        RawCue(idx=1, start=1405.0, end=1414.8, text="正片 C 段收尾"),
        RawCue(idx=2, start=1415.0, end=1417.0, text="次回予告"),
    ]
    assert detect_preview_range(
        jp_cues, duration=1425.0, episode=3, ed_range=(1310.0, 1400.0)
    ) == (1415.0, 1425.0)

    prefixed_cues = [
        RawCue(idx=1, start=1405.0, end=1414.8, text="正片 C 段收尾"),
        RawCue(idx=2, start=1415.2, end=1419.0, text="第57话 下集问题重重"),
    ]
    assert detect_preview_range(
        prefixed_cues, duration=1425.0, episode=57, ed_range=(1310.0, 1400.0)
    ) == (1415.2, 1425.0)


def test_next_ep_short_title_cue_preserves_niya_c_part():
    # 模拟《乱世千金》E08/E11：ED 后先有正片 C 段，末尾单条「下一集，...」
    cues = [
        RawCue(idx=1, start=1415.4, end=1428.2, text="新手冒险家上路要多小心喔"),
        RawCue(idx=2, start=1436.04, end=1438.20, text="下一集,冒险家出道"),
    ]
    preview = detect_preview_range(
        cues, duration=1445.1, episode=11, ed_range=(1323.0, 1413.0)
    )
    assert preview == (1436.0, 1445.1)
    assert is_in_preview_range(1415.4, 1428.2, preview) is False
    assert is_in_preview_range(1436.04, 1438.20, preview) is True


def test_numbered_next_episode_card_walks_back_contiguous_fx_corner():
    # 模拟《FX战士久留美》E01：1400.17–1415.18 连续 15s 小课堂，末尾出现 (第二話)
    cues = [
        RawCue(idx=1, start=1300.0, end=1308.0, text="正片结尾台词"),
        RawCue(idx=2, start=1400.17, end=1403.67, text="你知道吗 所谓的FX啊"),
        RawCue(idx=3, start=1404.10, end=1408.50, text="只要加上杠杆就能撬动大资金"),
        RawCue(idx=4, start=1409.10, end=1413.50, text="但亏损也会同倍放大喔"),
        RawCue(idx=5, start=1413.93, end=1415.18, text="(第二話)\n(有槓桿就沒問題)"),
        RawCue(idx=6, start=1415.20, end=1418.20, text="(插畫：某某)"),
    ]
    preview = detect_preview_range(
        cues, duration=1425.0, episode=1, ed_range=(1310.0, 1400.0)
    )
    assert preview == (1400.2, 1425.0)
    assert is_in_preview_range(1400.17, 1403.67, preview) is True
    assert is_in_preview_range(1300.0, 1308.0, preview) is False


def test_numbered_next_episode_card_stops_at_gap_after_c_part():
    # 若 ED 后先有一段 C 段，隔 >2s 空隙再进有声预告 + (第N+1話)，绝不吞并前面的 C 段
    cues = [
        RawCue(idx=1, start=1392.0, end=1397.0, text="这段是 ED 后的正片 C 段反转"),
        RawCue(
            idx=2,
            start=1401.24,
            end=1404.00,
            text="(第十一話 全都得自己負責吧)\n萌智子 聽說最近的數據顯示",
        ),
        RawCue(idx=3, start=1404.50, end=1415.00, text="九成的人都在悄悄爆仓喔"),
    ]
    preview = detect_preview_range(
        cues, duration=1425.1, episode=10, ed_range=(1310.0, 1390.0)
    )
    assert preview == (1401.2, 1425.1)
    assert is_in_preview_range(1392.0, 1397.0, preview) is False


def test_coexistence_of_anchor_b_and_anchor_a_and_optional_episode():
    # 1. 锚点 B 在前（1401s 小剧场簇）、锚点 A 在后（1420s）：取更早的锚点 B 簇首 [1401.0, 1425.0]
    b_then_a = [
        RawCue(idx=1, start=1401.0, end=1404.5, text="你知道吗 所谓的FX啊"),
        RawCue(idx=2, start=1405.0, end=1410.0, text="(第十一話 全都得自己負責吧)"),
        RawCue(idx=3, start=1410.5, end=1419.5, text="九成的人都在悄悄爆仓喔"),
        RawCue(idx=4, start=1420.0, end=1424.0, text="下集预告"),
    ]
    assert detect_preview_range(
        b_then_a, duration=1425.0, episode=10, ed_range=(1310.0, 1400.0)
    ) == (1401.0, 1425.0)

    # 2. 锚点 A 在前（1420.5s，紧随 C 段 [1414.0, 1419.5]）、锚点 B 在后（1422.0s）：
    # 停在锚点 A [1420.5, 1425.0]，绝不倒推吞并前置 C 段
    a_then_b = [
        RawCue(idx=1, start=1414.0, end=1419.5, text="这是 ED 后的正片 C 段台词"),
        RawCue(idx=2, start=1420.5, end=1421.8, text="下集预告"),
        RawCue(idx=3, start=1422.0, end=1424.5, text="(第十一話 全都得自己負責吧)"),
    ]
    preview_ab = detect_preview_range(
        a_then_b, duration=1425.0, episode=10, ed_range=(1310.0, 1400.0)
    )
    assert preview_ab == (1420.5, 1425.0)
    assert is_in_preview_range(1414.0, 1419.5, preview_ab) is False

    # 3. episode=None（默认签名）：照常识别锚点 A，遇到仅含锚点 B 的字幕安全返回 None 而不抛 TypeError
    assert detect_preview_range(a_then_b, duration=1425.0) == (1420.5, 1425.0)
    b_only = [
        RawCue(idx=1, start=1401.0, end=1405.0, text="(第十一話 全都得自己負責吧)"),
    ]
    assert detect_preview_range(b_only, duration=1425.0, episode=None) is None


def test_unsorted_dual_track_cues_are_sorted_chronologically_before_scan_and_walkback():
    # 双轨字幕常见排布：屏幕注释轨（标题卡）统一挂在文件末尾，时间乱序
    unsorted_fx = [
        RawCue(idx=1, start=1300.0, end=1308.0, text="正片结尾台词"),
        RawCue(idx=2, start=1409.10, end=1413.50, text="但亏损也会同倍放大喔"),
        RawCue(idx=3, start=1400.17, end=1403.67, text="你知道吗 所谓的FX啊"),
        RawCue(idx=4, start=1404.10, end=1408.50, text="只要加上杠杆就能撬动大资金"),
        RawCue(idx=5, start=1415.20, end=1418.20, text="(插畫：某某)"),
        RawCue(idx=6, start=1413.93, end=1415.18, text="(第二話)\n(有槓桿就沒問題)"),
    ]
    assert detect_preview_range(
        unsorted_fx, duration=1425.0, episode=1, ed_range=(1310.0, 1400.0)
    ) == (1400.2, 1425.0)

    unsorted_headers = [
        RawCue(idx=1, start=1422.0, end=1424.5, text="下一集,冒险家出道"),
        RawCue(idx=2, start=1418.4, end=1420.0, text="（下集預告）"),
    ]
    assert detect_preview_range(
        unsorted_headers, duration=1425.0, episode=11, ed_range=(1310.0, 1400.0)
    ) == (1418.4, 1425.0)


def test_rejects_mismatched_episode_number_and_conversational_false_positives():
    # 季终集或正片悬念 C 段：提及非 N+1 集号、日常疑问句、复合词（第二回合/第二集训）均不误判
    cues = [
        RawCue(idx=1, start=1417.4, end=1424.0, text="从第一话开始就一直在算计我们吗？"),
        RawCue(idx=2, start=1424.5, end=1426.0, text="下一集漫画什么时候才发售啊？"),
        RawCue(idx=3, start=1426.2, end=1427.0, text="下一集动画"),
        RawCue(idx=4, start=1427.1, end=1427.8, text="下一集 动画"),
        RawCue(idx=5, start=1427.9, end=1428.7, text="下一集，再说吧"),
        RawCue(idx=6, start=1428.8, end=1429.8, text="下次再见"),
    ]
    assert (
        detect_preview_range(
            cues, duration=1430.0, episode=11, ed_range=(1320.0, 1415.0)
        )
        is None
    )
    ep1_compound_c_part = [
        RawCue(idx=1, start=1418.0, end=1422.0, text="第二回合，开始！"),
        RawCue(idx=2, start=1422.5, end=1426.0, text="第二集训正式启动！"),
    ]
    assert (
        detect_preview_range(
            ep1_compound_c_part, duration=1430.0, episode=1, ed_range=(1310.0, 1400.0)
        )
        is None
    )
    assert (
        detect_preview_range(
            cues, duration=120.0, episode=1, ed_range=None
        )
        is None
    )
    assert round_preview_range((1425.0, 1425.0), duration=1425.0) is None


def test_handles_real_ocr_quirks_ellipsis_question_card_spaced_next_and_split_header():
    # 1. 《FX战士久留美》E02 真实 OCR：括号集号标题自身带省略号与问号 (第三話 舌一定得停損嗎…？)
    fx_e02_cues = [
        RawCue(idx=1, start=1400.92, end=1403.42, text="真的很多管閒事呢"),
        RawCue(idx=2, start=1403.42, end=1415.18, text="(第三話 舌一定得停損嗎…？)\n你聽懂了嗎 強制平倉君"),
    ]
    assert detect_preview_range(
        fx_e02_cues, duration=1425.1, episode=2, ed_range=(1310.0, 1400.5)
    ) == (1400.9, 1425.1)

    # 2. 《乱世千金》E01 真实 OCR：「下 一集,王都的工作」中间多识别出一个空格
    niya_e01_cues = [
        RawCue(idx=1, start=1421.69, end=1424.69, text="笑不出來啊,但還能走下去"),
        RawCue(idx=2, start=1436.71, end=1439.71, text="下 一集,王都的工作"),
    ]
    assert detect_preview_range(
        niya_e01_cues, duration=1445.1, episode=1, ed_range=(1344.0, 1434.0)
    ) == (1436.7, 1445.1)

    # 3. 《药屋少女的呢喃 S3》E08 原始 OCR：「第57話\n下集问题重車」被拆成双行，且退化短推断 ED 不遮蔽预告自身
    kusu_e08_cues = [
        RawCue(idx=1, start=1433.68, end=1436.68, text="第57話\n下集问题重車"),
    ]
    assert detect_preview_range(
        kusu_e08_cues, duration=1440.1, episode=8, ed_range=(1405.0, 1432.0)
    ) == (1433.7, 1440.1)
    assert detect_preview_range(
        kusu_e08_cues, duration=1440.1, episode=8, ed_range=(1433.68, 1436.68)
    ) == (1433.7, 1440.1)


def test_anchor_b_walkback_requires_regular_ed_within_lookback_distance():
    # 1. 常规 ED (1310.0, 1400.5) 且距锚点 <= 30s：FX E01 小课堂簇完整回溯至 1400.2s
    fx_cues = [
        RawCue(idx=1, start=1400.17, end=1403.67, text="你知道吗 所谓的FX啊"),
        RawCue(idx=2, start=1404.10, end=1408.50, text="只要加上杠杆就能撬动大资金"),
        RawCue(idx=3, start=1409.10, end=1413.50, text="但亏损也会同倍放大喔"),
        RawCue(idx=4, start=1413.93, end=1415.18, text="(第二話)\n(有槓桿就沒問題)"),
    ]
    assert detect_preview_range(
        fx_cues, duration=1425.0, episode=1, ed_range=(1310.0, 1400.5)
    ) == (1400.2, 1425.0)

    # 2. 紧挨在 (第11話) 前的正片 C 段台词：当 ed_range=None、退化短 ED、提前插入的特殊 ED、或距离超出 30s 时，均不向前吞并 C 段
    c_part_before_card = [
        RawCue(idx=1, start=1412.0, end=1416.0, text="这是 ED 后的正片反转第一句"),
        RawCue(idx=2, start=1416.8, end=1420.1, text="这是紧挨标题卡的正片 C 段末句"),
        RawCue(idx=3, start=1420.5, end=1424.5, text="(第十一話 夏日海洋之旅)"),
    ]
    for non_guarding_ed in (
        None,
        (1399.0, 1400.0),  # < 30s 退化短区间
        (1040.0, 1130.0),  # 提前插入的 ED + 5 分钟长 C 段
        (1300.0, 1389.0),  # 结束点距 1420.5 超过 30s 回溯上限
    ):
        assert detect_preview_range(
            c_part_before_card, duration=1426.0, episode=10, ed_range=non_guarding_ed
        ) == (1420.5, 1426.0)

    # 3. 纯职员表/版权行（credits.is_credits）阻断锚点 B 向前回溯，避免把职员表作桥吞入 C 段或拉进 ED 字幕
    bridged_by_credits = [
        RawCue(idx=1, start=1401.0, end=1404.5, text="这是 ED 后的正片 C 段末句"),
        RawCue(idx=2, start=1405.5, end=1407.5, text="© 某制作委员会"),
        RawCue(idx=3, start=1408.5, end=1412.0, text="你知道吗 所谓的FX啊"),
        RawCue(idx=4, start=1412.5, end=1416.0, text="(第二話)\n(有槓桿就沒問題)"),
    ]
    assert detect_preview_range(
        bridged_by_credits, duration=1425.0, episode=1, ed_range=(1310.0, 1400.0)
    ) == (1408.5, 1425.0)

    # 4. 起点超出或等于片长（c.start >= duration）的越界 cue 一律忽略，不触发回溯或假命中
    oob_cues = [
        RawCue(idx=1, start=1420.0, end=1424.0, text="正片收尾台词"),
        RawCue(idx=2, start=1425.0, end=1427.0, text="下集预告"),
        RawCue(idx=3, start=1426.0, end=1428.0, text="(第二話)"),
    ]
    assert (
        detect_preview_range(
            oob_cues, duration=1425.0, episode=1, ed_range=(1310.0, 1400.0)
        )
        is None
    )


def _locate_real_work_dir(repo_root: Path | None = None) -> Path | None:
    """定位本地 work/ 样本目录（支持主仓直跑或 git worktree 共享主仓 work/；不存在返回 None）。"""
    import subprocess
    from pathlib import Path as _Path

    base = repo_root if repo_root is not None else _Path(__file__).resolve().parent.parent
    direct = base / "work"
    if direct.is_dir():
        return direct
    if repo_root is not None:
        return None
    try:
        common = subprocess.check_output(
            ["git", "-C", str(base), "rev-parse", "--git-common-dir"],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return None
    candidate = (_Path(base) / common).resolve().parent / "work"
    return candidate if candidate.is_dir() else None


def test_locate_real_work_dir_returns_none_when_absent(tmp_path: Path):
    assert _locate_real_work_dir(tmp_path) is None


def test_real_work_episodes_preview_detection_and_c_part_preservation():
    import json
    from pathlib import Path

    from tenmin.ingest.normalize import build_track

    work_dir = _locate_real_work_dir()
    if work_dir is None:
        pytest.skip("本地 work/ 目录不存在，自动跳过真实番剧回归测试")

    checked = 0

    def _pick_srt(show_dir: Path, ep: int) -> tuple[Path, str] | None:
        for suffix, kind in (
            (f"E{ep:02d}.ocr.corrected.srt", "ocr"),
            (f"E{ep:02d}.ocr.srt", "ocr"),
            (f"E{ep:02d}.srt", "srt"),
        ):
            p = show_dir / "srt" / suffix
            if p.is_file():
                return p, kind
        return None

    def _ep_duration(show_dir: Path, ep: int, fallback: float) -> float:
        dpath = show_dir / "01_dialogue" / f"E{ep:02d}.dialogue.json"
        if dpath.is_file():
            return float(json.loads(dpath.read_text(encoding="utf-8"))["duration"])
        return fallback

    # 1. FX战士久留美：E01–E11 均精准检出 1400.2–1401.2s 起点的下集预告小课堂，大结局 E12 返回 None
    fx_dir = work_dir / "fx"
    if fx_dir.is_dir():
        for ep in range(1, 13):
            picked = _pick_srt(fx_dir, ep)
            if picked is None:
                continue
            srt_path, kind = picked
            dur = _ep_duration(fx_dir, ep, 1425.1)
            ed = (1310.0, 1400.5) if ep <= 11 else None
            track = build_track(
                srt_path, episode=ep, source=kind, show_title="FX战士久留美",
                ed_range=ed, duration=dur,
            )
            checked += 1
            if ep <= 11:
                assert track.preview_range is not None, f"fx E{ep:02d} 未检出下集预告"
                assert 1400.0 <= track.preview_range[0] <= 1401.5
                assert track.preview_range[1] == round(dur, 1)
                assert all(
                    ln.kind in ("credits", "noise")
                    for ln in track.lines
                    if ln.start >= track.preview_range[0]
                )
            else:
                assert track.preview_range is None

    # 2. 乱世千金：E01–E11 均检出 ~1436s 下集预告，且 E03/E08/E11 的 ED 后正片 C 段台词 100% 保留为 dialogue
    niya_dir = work_dir / "niya"
    if niya_dir.is_dir():
        c_part_anchors = {
            3: "学院生活即将开始",
            8: "你快回去啦",
            11: "新手冒险家上路要多小心喔",
        }
        for ep in range(1, 12):
            picked = _pick_srt(niya_dir, ep)
            if picked is None:
                continue
            srt_path, kind = picked
            dur = _ep_duration(niya_dir, ep, 1445.1)
            track = build_track(
                srt_path, episode=ep, source=kind, show_title="乱世千金",
                ed_range=(1323.0, 1413.0), duration=dur,
            )
            checked += 1
            assert track.preview_range is not None, f"niya E{ep:02d} 未检出下集预告"
            assert 1435.5 <= track.preview_range[0] <= 1437.0
            if ep in c_part_anchors:
                phrase = c_part_anchors[ep]
                assert any(
                    phrase in ln.text and ln.kind == "dialogue" for ln in track.lines
                ), f"niya E{ep:02d} 误伤了 C 段台词：{phrase}"

    # 3. 学生会也有洞：E01–E12 均检出末尾 5s 下集预告，且 E08/E10 紧贴预告前结束的 C 段末句完整保留
    seitokai_dir = work_dir / "seitokai"
    if seitokai_dir.is_dir():
        tight_c_parts = {
            8: "精神真好呢",
            10: "我也不知道",
        }
        for ep in range(1, 13):
            picked = _pick_srt(seitokai_dir, ep)
            if picked is None:
                continue
            srt_path, kind = picked
            dur = _ep_duration(seitokai_dir, ep, 1426.0)
            track = build_track(
                srt_path, episode=ep, source=kind, show_title="学生会也有洞",
                duration=dur,
            )
            checked += 1
            assert track.preview_range is not None, f"seitokai E{ep:02d} 未检出下集预告"
            assert dur - 6.0 <= track.preview_range[0] <= dur - 4.0
            if ep in tight_c_parts:
                phrase = tight_c_parts[ep]
                assert any(
                    phrase in ln.text and ln.kind == "dialogue" for ln in track.lines
                ), f"seitokai E{ep:02d} 误伤了紧邻预告的 C 段台词：{phrase}"

    # 4. 药屋少女的呢喃 S3：有下集标题卡的集检出末尾预告（含 E08 原始双行 OCR），大结局 E12 返回 None
    kusu_dir = work_dir / "kusuriya3"
    if kusu_dir.is_dir():
        for ep in range(1, 13):
            picked = _pick_srt(kusu_dir, ep)
            if picked is None:
                continue
            srt_path, kind = picked
            dur = _ep_duration(kusu_dir, ep, 1440.1)
            track = build_track(
                srt_path, episode=ep, source=kind, show_title="药屋少女的呢喃 第三季",
                duration=dur,
            )
            checked += 1
            if ep == 12:
                assert track.preview_range is None
            elif ep != 7:
                assert track.preview_range is not None, f"kusuriya3 E{ep:02d} 未检出下集预告"
                assert 1433.0 <= track.preview_range[0] <= 1436.5
        raw_e08 = kusu_dir / "srt" / "E08.ocr.srt"
        if raw_e08.is_file():
            raw_track = build_track(
                raw_e08, episode=8, source="ocr", duration=_ep_duration(kusu_dir, 8, 1440.1)
            )
            assert raw_track.preview_range == (1433.7, 1440.1)

    # 5. 恶女 E11：ED 后反派悬念正片 C 段无下集预告，返回 None 且台词完整保留
    akujo_srt = work_dir / "akujo" / "srt" / "E11.ocr.srt"
    if akujo_srt.is_file():
        dur = _ep_duration(work_dir / "akujo", 11, 1430.0)
        track_akujo = build_track(
            akujo_srt, episode=11, source="ocr", ed_range=(1320.0, 1415.0), duration=dur
        )
        checked += 1
        assert track_akujo.preview_range is None
        assert any(
            "百姓的心声" in ln.text and ln.kind == "dialogue" for ln in track_akujo.lines
        )

    if checked == 0:
        pytest.skip("本地 work/ 下未找到目标样本字幕，自动跳过")
