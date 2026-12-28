"""操作コンソールの「表示中 / 次」に出す文言（core/slide_text.py）。"""

from audio_score_follower.core.slide_text import fit_text, opening_slide, slide_preview
from audio_score_follower.core.state_manager import AppState

TRIGGERS = [
    {"measure": 1, "note": "一枚\n目の解説", "author": "平"},
    {"measure": 17, "note": "第二主題"},
    {"measure": 48},
]


def _preview(fired, *, triggers=TRIGGERS, following="第4楽章\n断頭台への行進"):
    state = AppState()
    state.set_movement(
        movement_id=1, xml_file="x", triggers=triggers, movement_number=2,
        total_movements=3, opening_slide="第1楽章\n夢、情熱", next_opening_slide=following,
    )
    state.set_last_fired(fired)
    return slide_preview(state.get_all())


def test_title_slide_is_up_until_the_first_trigger_fires():
    assert _preview(None) == (
        ("表示中（1枚目）", "第1楽章 夢、情熱"),
        ("次（1 小節目）", "一枚 目の解説 by 平"),
    )


def test_middle_of_the_deck():
    assert _preview(1) == (
        ("表示中（1 小節目）", "一枚 目の解説 by 平"), ("次（17 小節目）", "第二主題"),
    )
    assert _preview(17)[1] == ("次（48 小節目）", "48 小節目（note なし）")


def test_last_slide_is_followed_by_the_next_movements_first():
    assert _preview(48)[1] == ("次の曲（3曲目）", "第4楽章 断頭台への行進")


def test_last_slide_of_the_last_movement():
    assert _preview(48, following="")[1] == ("次", "なし（最後のスライド）")


def test_movement_without_triggers_goes_straight_to_the_next():
    current, following = _preview(None, triggers=[])
    assert current[1] == "第1楽章 夢、情熱"
    assert following[0] == "次の曲（3曲目）"


def test_playback_movement_has_no_slide_number():
    state = AppState()
    state.set_movement(movement_id=3, xml_file="x", triggers=[], opening_slide="🎬 動画 a.mp4")
    state.set_playback()
    assert slide_preview(state.get_all())[0] == ("表示中", "🎬 動画 a.mp4")


def test_opening_slide():
    assert opening_slide({"id": 4, "title_note": "第4楽章"}) == "第4楽章"
    assert opening_slide({"id": 4}) == "4楽章 1枚目（title_note 未設定）"
    assert opening_slide({"id": 3, "video": "C:/m/幻想3.mp4"}) == "🎬 動画 幻想3.mp4"


def test_fit_text_breaks_anywhere_and_marks_the_cut():
    assert fit_text("あいうえお", len, 2, 3) == "あい\nうえ\nお"
    assert fit_text("あいうえお", len, 2, 2) == "あい\nう…"
    assert fit_text("あい うえ", len, 2, 3) == "あい\nうえ"
    assert fit_text("", len, 2, 3) == ""
