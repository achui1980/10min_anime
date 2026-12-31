"""逐句替换原片映射。每次撤销后从基准画面重建，复查新露出的邻段。"""

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby, pairwise

from tenmin.models import DialogueTrack, Timeline, TimelineSegment
from tenmin.render.timeline import _directional_frame_count, align_to_frame, source_intervals
from tenmin.script.alignment import Bindings, CueRef, dialogue, valid_parts
from tenmin.script.budget import narration_chars

_EPS = 1e-9  # 基准段按秒累计的浮点误差，不用作禁区余量。


@dataclass(frozen=True)
class _Target:
    start: float
    end: float
    mid: float
    beat: str


@dataclass
class _Piece:
    segment: TimelineSegment
    targets: tuple[_Target, ...] = ()
    # 原段残片参与合并时锁定源位置，后续移窗不能带走原画面。
    fixed: bool = False
    original: TimelineSegment | None = None


@dataclass
class _Limits:
    fps: float | None
    duration: float
    forbidden: list[tuple[float, float]]
    minimum: float
    backtrack: float

    def fit(self, start: float, end: float, targets: tuple[_Target, ...], *,
            fixed: float | None = None, neighbors: Sequence[TimelineSegment] = (),
            ) -> _Piece | None:
        """在每个中点所在的合法区间内求共同起点；已知 fps 时在整数帧上求交。"""
        fps = self.fps
        length = end - start
        frames = round(length * fps) if fps else None
        if fps and abs(frames / fps - length) > _EPS:
            return None
        bans = self.forbidden + [(s.source_start, s.source_end) for s in neighbors]
        low, high = 0.0, self.duration
        for t in targets:
            for a, b in bans:
                if t.mid < a:
                    high = min(high, a)
                elif t.mid >= b:
                    low = max(low, b)
                else:
                    return None
        desired = targets[0].mid - ((targets[0].start - start) + (targets[0].end - start)) / 2
        if fps:
            lo = _directional_frame_count(low, fps, up=True)
            hi = _directional_frame_count(high, fps, up=False) - frames
            for t in targets:
                mid = _directional_frame_count(t.mid, fps, up=False)
                lo = max(lo, mid - round((t.end - start) * fps) + 1)
                hi = min(hi, mid - round((t.start - start) * fps))
            tick = min(hi, max(lo, math.floor(desired * fps + .5)))
            if fixed is not None:
                tick = round(fixed * fps)
            source, stop = tick / fps, (tick + frames) / fps
        else:
            lo, hi = low, high - length
            for t in targets:
                lo = max(lo, t.mid - (t.end - start) + _EPS)
                hi = min(hi, t.mid - (t.start - start))
            source = fixed if fixed is not None else min(hi, max(lo, desired))
            stop = source + length
        if fixed is not None and abs(source - fixed) > _EPS:
            return None
        if not low <= source < stop <= high:
            return None
        if any(not source + (t.start - start) <= t.mid < source + (t.end - start)
               for t in targets):
            return None
        seg = TimelineSegment(beat_id=targets[0].beat, timeline_start=start, timeline_end=end,
                              source_start=source, source_end=stop)
        return _Piece(seg, targets, fixed is not None)


def _targets(timeline: Timeline, cues: Sequence[CueRef], bindings: Bindings,
             track: DialogueTrack, limits: _Limits, counts: Counter) -> list[_Target]:
    lines = dialogue(track)
    result = []
    for ref, cue in zip(cues, timeline.subtitles, strict=True):
        parts = bindings.get(ref.id, [])
        if not valid_parts(parts, ref, lines):
            counts['无依据'] += 1
            continue
        total = narration_chars(cue.text)
        weight = 0
        right = cue.start
        for part in parts:
            left = right
            weight += narration_chars(part.text)
            right = (cue.end if weight == total else
                     cue.start + (cue.end - cue.start) * weight / total)
            if not part.dialogue_id:
                counts['无依据'] += 1
                continue
            counts['候选'] += 1
            a, b = (align_to_frame(x, limits.fps) for x in (left, right))
            if a >= b:
                counts['太短'] += 1
                continue
            # 同时检查原始边界和吸附后的边界，不能借舍入越过幕或留白。
            lo, hi = min(left, a), max(right, b)
            touched = [s for s in timeline.segments
                       if s.timeline_start < hi - _EPS and s.timeline_end > lo + _EPS]
            if (len({s.beat_id for s in touched}) != 1 or
                    touched[0].timeline_start > lo + _EPS or touched[-1].timeline_end < hi - _EPS
                    or any(h.start < hi - _EPS and h.end > lo + _EPS
                           for h in timeline.hold_windows)):
                counts['冲突'] += 1
                continue
            for s in touched:
                if abs(a - s.timeline_start) < _EPS:
                    a = s.timeline_start
                if abs(b - s.timeline_end) < _EPS:
                    b = s.timeline_end
            line = lines[part.dialogue_id]
            target = _Target(a, b, (line.start + line.end) / 2, touched[0].beat_id)
            if not 0 <= line.start < line.end <= limits.duration or not limits.fit(a, b, (target,)):
                counts['禁区'] += 1
            elif result and result[-1].end > a:
                counts['冲突'] += 1
            else:
                result.append(target)
    return result


def _overlay(base: list[TimelineSegment], targets: list[_Target], limits: _Limits) -> list[_Piece]:
    """按基准段裁出未覆盖部分，跨原切点的候选只插入一次。"""
    pieces = []
    for t in targets:
        piece = limits.fit(t.start, t.end, (t,))
        if piece is None:
            raise RuntimeError(f'逐句绑定：已验证的候选窗口 [{t.start}, {t.end}) 无法重建')
        pieces.append(piece)
    index = 0
    for s in base:
        cursor = s.timeline_start
        while index < len(targets) and targets[index].start < s.timeline_end:
            t = targets[index]
            if cursor < t.start:
                pieces.append(_slice(s, cursor, t.start))
            cursor = min(t.end, s.timeline_end)
            if t.end > s.timeline_end:
                break
            index += 1
        if cursor < s.timeline_end:
            pieces.append(_slice(s, cursor, s.timeline_end))
    return sorted(pieces, key=lambda p: p.segment.timeline_start)


def _slice(s: TimelineSegment, a: float, b: float) -> _Piece:
    if (a, b) == (s.timeline_start, s.timeline_end):
        return _Piece(s, fixed=True)
    lo, hi = source_intervals([s], a, b)[0]
    return _Piece(TimelineSegment(beat_id=s.beat_id, timeline_start=a, timeline_end=b,
                                  source_start=lo, source_end=hi), fixed=True, original=s)


def _join(left: _Piece, right: _Piece, limits: _Limits) -> _Piece | None:
    a, b = left.segment, right.segment
    if a.beat_id != b.beat_id or a.timeline_end != b.timeline_start:
        return None
    if left.fixed and right.fixed and abs(a.source_end - b.source_start) > _EPS:
        return None
    fixed = None
    if left.fixed:
        fixed = a.source_start
    elif right.fixed:
        fixed = b.source_start - a.duration
    targets = left.targets + right.targets
    if not targets:
        # 只消除同速连续原画面的冗余切点，不重新授权或移动原片。
        if any(abs(s.duration - (s.timeline_end - s.timeline_start)) > _EPS for s in (a, b)):
            return None
        segment = a.model_copy(update={'timeline_end': b.timeline_end, 'source_end': b.source_end})
        # 合并段的下一跳沿用最右侧原段的起点判定是否为既有倒跳。
        return _Piece(segment, fixed=True, original=right.original or b)
    return limits.fit(a.timeline_start, b.timeline_end, targets, fixed=fixed)


def _merge_short(pieces: list[_Piece], limits: _Limits) -> tuple[_Target, ...]:
    i = 0
    while i < len(pieces):
        p = pieces[i]
        if (not p.targets and not p.original) or p.segment.duration + _EPS >= limits.minimum:
            i += 1
            continue
        for j in (i - 1, i):
            if 0 <= j < len(pieces) - 1:
                merged = _join(pieces[j], pieces[j + 1], limits)
                if merged:
                    pieces[j:j + 2] = [merged]
                    i = j
                    break
        else:
            if p.targets:
                return p.targets
            # 两侧都切出了残片时，先撤销较晚的候选。
            if i + 1 < len(pieces) and pieces[i + 1].targets:
                return pieces[i + 1].targets
            return pieces[i - 1].targets
    return ()


def _conflict(a: TimelineSegment, b: TimelineSegment, limits: _Limits) -> bool:
    overlap = a.source_end > b.source_start + _EPS and b.source_end > a.source_start + _EPS
    return overlap or (a.beat_id == b.beat_id and
                       a.source_start - b.source_start > limits.backtrack + _EPS)


def _resolve(pieces: list[_Piece], limits: _Limits) -> tuple[_Target, ...]:
    for i, (left, right) in enumerate(pairwise(pieces)):
        a, b = left.segment, right.segment
        if not (left.targets or right.targets):
            # 残片裁掉开头后，原本合法的下一跳也可能变成倒跳。
            if (left.original and i and a.beat_id == b.beat_id and
                    left.original.source_start - b.source_start <= limits.backtrack + _EPS
                    < a.source_start - b.source_start):
                return pieces[i - 1].targets
            continue
        if not _conflict(a, b, limits):
            continue
        if a.source_end > b.source_start and b.source_end > a.source_start:
            # 先挪后句，再尝试挪前句；不得重开已检查过的左边界。
            if not right.fixed:
                moved = limits.fit(b.timeline_start, b.timeline_end, right.targets, neighbors=[a])
                if moved and not _conflict(a, moved.segment, limits):
                    right.segment = moved.segment
                    continue
            if not left.fixed:
                prev = [pieces[i - 1].segment] if i else []
                moved = limits.fit(a.timeline_start, a.timeline_end, left.targets,
                                   neighbors=[*prev, b])
                if (moved and not _conflict(moved.segment, b, limits) and
                        (not prev or not _conflict(prev[0], moved.segment, limits))):
                    left.segment = moved.segment
                    continue
                if not right.fixed:
                    # 两个中点很近，单侧无法平移时尝试共用连续源窗。
                    joined = _join(left, right, limits)
                    if joined and (not prev or not _conflict(prev[0], joined.segment, limits)):
                        start = joined.segment.source_start
                        first = limits.fit(a.timeline_start, a.timeline_end, left.targets,
                                           fixed=start)
                        second = limits.fit(b.timeline_start, b.timeline_end, right.targets,
                                            fixed=start + a.duration)
                        if first and second:
                            left.segment, right.segment = first.segment, second.segment
                            continue
        return right.targets or left.targets
    return ()


def _spans(segments: list[TimelineSegment]) -> list[tuple[str, float, float]]:
    """保留每幕在成片上的实际范围，包括已发生漂移的基准段。"""
    spans = []
    for beat, group in groupby(segments, key=lambda s: s.beat_id):
        pieces = list(group)
        spans.append((beat, pieces[0].timeline_start, pieces[-1].timeline_end))
    return spans


def _hold_runs(
    segments: list[TimelineSegment], start: float, end: float,
) -> list[tuple[float, float]]:
    """按播放顺序比较留白；连续原画面少一个切点不改变覆盖。"""
    runs = []
    for a, b in source_intervals(segments, start, end):
        if runs and abs(runs[-1][1] - a) <= _EPS:
            runs[-1] = (runs[-1][0], b)
        else:
            runs.append((a, b))
    return runs


def _preserved(base: Timeline, segments: list[TimelineSegment]) -> bool:
    if _spans(base.segments) != _spans(segments):
        return False
    for sequence in (base.segments, segments):
        if any(a.timeline_end != b.timeline_start for a, b in pairwise(sequence)):
            return False
    for h in base.hold_windows:
        before = _hold_runs(base.segments, h.start, h.end)
        after = _hold_runs(segments, h.start, h.end)
        if len(before) != len(after) or any(
            abs(a - c) > _EPS or abs(b - d) > _EPS
            for (a, b), (c, d) in zip(before, after, strict=True)
        ):
            return False
    return True


def _unchanged(base: Timeline, piece: _Piece) -> bool:
    s = piece.segment
    intervals = source_intervals(base.segments, s.timeline_start, s.timeline_end)
    return (len(intervals) == 1 and abs(intervals[0][0] - s.source_start) <= _EPS
            and abs(intervals[0][1] - s.source_end) <= _EPS)


def apply_alignment(
    timeline: Timeline, cues: Sequence[CueRef], bindings: Bindings, track: DialogueTrack, *,
    source_duration: float, min_clip_seconds: float, max_backtrack_seconds: float,
) -> tuple[Timeline, list[str]]:
    """按旁白先后选择可安全替换的窗口；统计以子句为单位。"""
    if timeline.episode != track.episode:
        raise ValueError('逐句绑定对白与时间轴集号不一致')
    if (len(cues) != len(timeline.subtitles) or
            any(c.id != i or c.text != timeline.subtitles[i - 1].text
                for i, c in enumerate(cues, 1)) or
            any((a.chunk, a.ordinal) >= (b.chunk, b.ordinal) for a, b in pairwise(cues))):
        return timeline, ['逐句绑定字幕文本或顺序不一致，保留原时间轴']
    bans = [r for r in (track.op_range, track.ed_range, track.preview_range,
                        *track.exclude_ranges) if r]
    for h in timeline.hold_windows:
        bans.append((h.source_start, h.source_end))
        bans.extend(source_intervals(timeline.segments, h.start, h.end))
    limits = _Limits(timeline.frame_rate, source_duration, bans, min_clip_seconds,
                     max_backtrack_seconds)
    counts = Counter()
    targets = _targets(timeline, cues, bindings, track, limits, counts)
    result = timeline
    while targets:
        pieces = _overlay(timeline.segments, targets, limits)
        rejected = _merge_short(pieces, limits)
        reason = '太短' if rejected else '冲突'
        # 合并窗口内较早的句子单独重算仍可能成立，每轮只撤销最后一句。
        rejected = (rejected or _resolve(pieces, limits))[-1:]
        if not rejected:
            # 移窗有时恰好回到原映射。去掉无意义的切点后再查一次邻段。
            rejected = tuple(t for p in pieces if p.targets and _unchanged(timeline, p)
                             for t in p.targets)
            reason = '原样'
        if rejected:
            counts[reason] += len(rejected)
            targets = [t for t in targets if t not in rejected]
            continue
        segments = [p.segment for p in pieces]
        if not _preserved(timeline, segments):
            counts['冲突'] += len(targets)
            break
        counts['采用'] = len(targets)
        result = timeline.model_copy(update={
            'segments': segments, 'alignment_frame_lock': timeline.frame_rate is not None,
        })
        break
    labels = ('候选', '采用', '无依据', '太短', '冲突', '禁区', '原样')
    summary = '，'.join(f'{k} {counts[k]}' for k in labels)
    return result, [f'逐句绑定：{summary}']
