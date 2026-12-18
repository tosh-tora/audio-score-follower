"""トリガーの発火判定と手動 → の再同期（core/trigger_engine.py）。

小節がトリガー小節を「表示せずに通過」しても発火を失わないこと、
通過済みトリガーへの → がカウントを巻き戻さないことを固定する。
"""
import threading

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
    def measure_to_ref_time(self, measure, _mapper):
        return float(measure)


def _engine(triggers, seeks=None):
    state = AppState()
    state.set_movement(movement_id=4, xml_file="x.mxl", triggers=triggers, total_measures=200)
    engine = TriggerEngine(
        state=state,
        cooldown=CooldownTimer(3.0),
        slide_controller=_FakeSlides(),
        stop_event=threading.Event(),
        get_oltw=lambda: None,
        get_warp_lookup=lambda: _FakeLookup(),
        get_score_mapper=lambda: object(),
        get_cooldown_seconds=lambda: 3.0,
        notify_seek=lambda: None,
    )
    if seeks is not None:
        engine._seek_oltw_to_ref_time = lambda t, **_kw: seeks.append(t)
    return engine


def _at(engine, measure):
    engine.state.update_beat_measure(float(measure * 4), measure, 1.0)


TRIGGERS = [{"measure": 1}, {"measure": 6}, {"measure": 13}]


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
    scenes = [{"measure": 1, "video": "a"}, {"measure": 20, "video": "b"}, {"measure": 41, "video": "c"}]
    engine = _engine(scenes)
    assert engine._pick_due_trigger(scenes, 45)["measure"] == 41
    assert engine._fired_trigger_measures == {1, 20}


def test_manual_right_on_a_passed_trigger_does_not_rewind_the_count():
    # 1 小節目のトリガーが残ったまま → を押すと、カウントが 1 に戻っていた
    seeks = []
    engine = _engine(TRIGGERS, seeks)
    _at(engine, 35)
    engine.advance_to_next_trigger()
    assert engine.slide_controller.presses == ["right"]
    assert 1 in engine._fired_trigger_measures
    assert seeks == []


def test_manual_right_on_an_upcoming_trigger_still_re_anchors():
    seeks = []
    engine = _engine(TRIGGERS, seeks)
    engine._fired_trigger_measures.add(1)
    _at(engine, 3)
    engine.advance_to_next_trigger()
    assert engine.slide_controller.presses == ["right"]
    assert seeks == [6.0]
