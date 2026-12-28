"""トリガーの発火判定と手動 → / ← の再同期（core/trigger_engine.py）。

小節がトリガー小節を「表示せずに通過」しても発火を失わないこと、
手動操作の結果を自動発火が打ち消さないことを固定する。
"""
import threading
import time
import types

import pytest

from audio_score_follower.core.cooldown_timer import CooldownTimer
from audio_score_follower.core.state_manager import AppState
from audio_score_follower.core.trigger_engine import TriggerEngine


class _FakeSlides:
    def __init__(self):
        self.presses = []
        self.calls = []

    def press(self, action):
        self.presses.append(action)

    def play_video(self, path, next_path=None):
        self.calls.append(path)


class _FakeLookup:
    """1 小節 = 1 秒、小節 N の頭が N 秒。10 frames/s。"""

    feature_config = types.SimpleNamespace(effective_frame_rate=lambda: 10.0)

    def measure_to_ref_time(self, measure, _mapper):
        return float(measure)

    def ref_to_measure_and_beat(self, ref_time, _mapper):
        return max(1, int(ref_time)), 0.0, ref_time * 4


class _FakeOltw:
    def __init__(self):
        self.seeks = []

    def seek(self, frame, *, allow_catchup=True):
        self.seeks.append(frame)


def _engine(triggers):
    state = AppState()
    state.set_movement(movement_id=4, xml_file="x.mxl", triggers=triggers, total_measures=200)
    oltw = _FakeOltw()
    engine = TriggerEngine(
        state=state,
        cooldown=CooldownTimer(3.0),
        slide_controller=_FakeSlides(),
        stop_event=threading.Event(),
        get_oltw=lambda: oltw,
        get_warp_lookup=lambda: _FakeLookup(),
        get_score_mapper=lambda: object(),
        get_cooldown_seconds=lambda: 3.0,
        notify_seek=lambda: None,
    )
    engine.oltw = oltw
    return engine


def _at(engine, measure, confidence=0.8):
    engine.state.update_beat_measure(float(measure * 4), measure, 1.0)
    engine.state.set_confidence(confidence)


@pytest.fixture
def run_loop():
    """Run the real trigger loop for a while (no tracking frames arrive)."""
    started = []

    def run(engine, seconds):
        engine.start()
        started.append(engine)
        time.sleep(seconds)

    yield run
    for engine in started:
        engine._stop_event.set()
        engine._thread.join(2.0)


TRIGGERS = [{"measure": 1}, {"measure": 6}, {"measure": 13}]
SCENES = [
    {"measure": 1, "video": "a"},
    {"measure": 20, "video": "b"},
    {"measure": 41, "video": "c"},
]


# ---- auto firing ----------------------------------------------------------

def test_trigger_whose_measure_was_never_shown_still_fires():
    # 追随が 2 小節目から始まると 1 小節目のトリガーは「一致」しない。
    # 取りこぼすと以後のスライドが全部 1 枚遅れる
    engine = _engine(TRIGGERS)
    trig = engine._pick_due_trigger(TRIGGERS, current_measure=2)
    assert trig["measure"] == 1


def test_passed_triggers_catch_up_lowest_first_one_at_a_time():
    engine = _engine(TRIGGERS)
    assert engine._pick_due_trigger(TRIGGERS, 14)["measure"] == 1
    engine._fired_trigger_measures.add(1)
    assert engine._pick_due_trigger(TRIGGERS, 14)["measure"] == 6


def test_nothing_due_before_the_trigger_measure_or_once_fired():
    engine = _engine(TRIGGERS)
    engine._fired_trigger_measures.update({1, 6})
    assert engine._pick_due_trigger(TRIGGERS, 12) is None
    engine._fired_trigger_measures.add(13)
    assert engine._pick_due_trigger(TRIGGERS, 50) is None


def test_video_movement_plays_only_the_latest_passed_scene():
    # シーン動画はトリガー自身の動画を流すので、飛ばしたシーンを後から流さない
    engine = _engine(SCENES)
    assert engine._pick_due_trigger(SCENES, 45)["measure"] == 41
    assert engine._fired_trigger_measures == {1, 20}


def test_movement_switch_never_pairs_old_measure_with_new_triggers(run_loop):
    # 小節とトリガー一覧を別々に読むと、前の楽章の 180 小節目で新しい楽章の
    # トリガーが「通過済み」になり、演奏前にスライドが進む
    engine = _engine([{"measure": 300}])
    _at(engine, 180)
    real = engine.state.get_all

    def switch_right_after_the_snapshot():
        snap = real()
        engine.state.get_all = real
        engine.state.set_movement(
            movement_id=5, xml_file="y.mxl", triggers=TRIGGERS, total_measures=500
        )
        return snap

    engine.state.get_all = switch_right_after_the_snapshot
    run_loop(engine, 0.2)
    assert engine.slide_controller.presses == []


# ---- manual → -------------------------------------------------------------

def test_manual_right_on_a_passed_trigger_does_not_rewind_the_count():
    # 1 小節目のトリガーが残ったまま → を押すと、カウントが 1 に戻っていた
    engine = _engine(TRIGGERS)
    _at(engine, 35)
    engine.advance_to_next_trigger()
    assert engine.slide_controller.presses == ["right"]
    assert 1 in engine._fired_trigger_measures
    assert engine.oltw.seeks == []


def test_manual_right_on_an_upcoming_trigger_still_re_anchors():
    engine = _engine(TRIGGERS)
    engine._fired_trigger_measures.add(1)
    _at(engine, 3)
    engine.advance_to_next_trigger()
    assert engine.slide_controller.presses == ["right"]
    assert engine.oltw.seeks == [60]


@pytest.mark.parametrize("mismatched, confidence", [(True, 0.8), (False, 0.1)])
def test_manual_right_re_anchors_a_count_that_cannot_be_trusted(mismatched, confidence):
    # 演奏は 13 小節目、カウントは誤って 50。ずれ疑い中の → は位置の補正
    engine = _engine(TRIGGERS)
    engine._fired_trigger_measures.update({1, 6})
    _at(engine, 50, confidence)
    engine.state.set_mismatch(mismatched)
    engine.advance_to_next_trigger()
    assert engine.oltw.seeks == [130]
    assert engine.state.get_all()["measure"] == 13


def test_manual_right_in_a_video_movement_plays_the_latest_passed_scene():
    engine = _engine(SCENES)
    _at(engine, 45)
    engine.advance_to_next_trigger()
    assert engine.slide_controller.calls == ["c"]
    assert engine._fired_trigger_measures == {1, 20, 41}


# ---- manual ← -------------------------------------------------------------

def _undo_six_at_measure_nine():
    engine = _engine(TRIGGERS)
    engine._fired_trigger_measures.update({1, 6})
    _at(engine, 9)
    engine.back_to_prev_trigger()
    return engine


def test_manual_left_is_not_undone_by_the_auto_loop(run_loop):
    # フレームが届かない（音源終了後など）とカウントは古いまま。取り消した
    # トリガーが「通過済み・未発火」に見えて即座に再発火していた
    engine = _undo_six_at_measure_nine()
    run_loop(engine, 0.8)
    assert engine.slide_controller.presses == ["left"]
    assert engine.state.get_all()["measure"] == 5


def test_manual_left_survives_a_frame_computed_before_the_seek(run_loop):
    engine = _undo_six_at_measure_nine()
    _at(engine, 9)  # an in-flight frame publishes the old measure
    run_loop(engine, 0.2)
    assert engine.slide_controller.presses == ["left"]


def test_undone_trigger_fires_again_when_the_music_reaches_it(run_loop):
    engine = _undo_six_at_measure_nine()
    _at(engine, 6)
    run_loop(engine, 0.9)
    assert engine.slide_controller.presses == ["left", "right"]


# ---- 操作コンソールの「表示中」 --------------------------------------------

def test_last_fired_measure_follows_every_slide_change():
    engine = _engine(TRIGGERS)

    def shown():
        return engine.state.get_all()["last_fired_measure"]

    assert shown() is None
    _at(engine, 14)  # 3 枚分飛んでも、送ったのは 1 枚
    engine._poll_once()
    assert shown() == 1
    engine.advance_to_next_trigger()
    assert shown() == 6
    engine.back_to_prev_trigger()
    assert shown() == 1
    engine.reset_for_movement()
    assert shown() is None
