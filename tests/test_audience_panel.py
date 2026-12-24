#!/usr/bin/env python3
"""聴衆向けパネル（Issue #8）の表示ロジック。Tk / Playwright なしで検証する。"""
import pytest

from audio_score_follower.core.state_manager import AppState
from audio_score_follower.ui.audience_panel import (
    HOST_HTML,
    LOST_CONFIDENCE_SEC,
    build_panel_view,
    pick_presentation_screen,
    resolve_decks,
    resolve_status,
    to_embed_url,
)


def _tracking(**over):
    state = AppState().get_all()
    state.update(is_locked_in=True, measure=17, beat_in_measure=2.7,
                 display_confidence=0.8)
    state.update(over)
    return state


# ---------------------------------------------------------------- 状態表示
@pytest.mark.parametrize("over, level", [
    ({"waiting_for_start": True}, "waiting"),
    ({"performance_ended": True}, "waiting"),
    ({"is_locked_in": False}, "acquiring"),
    ({"is_in_inertia": True}, "lost"),
    ({"is_mismatched": True}, "lost"),
    ({}, "tracking"),
])
def test_status_level(over, level):
    assert build_panel_view(_tracking(**over), now=0.0).status_level == level


def test_every_status_level_has_a_berlioz_face():
    # host.html が顔を描き忘れた level では、ベルリオーズの顔が空白になる
    levels = {
        resolve_status(_tracking(**over), conf_level=conf, now=10.0, low_since=0.0)[1]
        for over in ({"waiting_for_start": True}, {"is_locked_in": False},
                     {"is_in_inertia": True}, {})
        for conf in ("good", "mid", "low")
    }
    assert levels == {"waiting", "acquiring", "lost", "tracking", "checking"}
    html = HOST_HTML.read_text(encoding="utf-8")
    for mood in levels | {"manual"}:
        assert f'class="mood mood-{mood}"' in html, mood
        assert f'[data-mood="{mood}"] .disc' in html, mood


def test_page_gets_only_the_status_and_the_flash():
    # 聴衆パネルはベルリオーズの顔と状態ラベルだけ。楽章・小節・拍・確信度は出さない
    js = build_panel_view(_tracking(movement_id=4, manual_adjust_at=0.0), now=0.5).to_js()
    assert js == {"status": "追随中", "status_level": "tracking", "manual": True}


def test_host_html_draws_no_numbers():
    html = HOST_HTML.read_text(encoding="utf-8")
    for gone in ('id="movement"', 'id="measure"', 'id="beat"', 'id="confidence"', "--theme"):
        assert gone not in html, gone


def test_host_html_hides_the_overlay_on_request():
    # slide_controller が status_overlay=False で付ける ?overlay=0 を host.html が読む
    html = HOST_HTML.read_text(encoding="utf-8")
    assert 'params.get("overlay") === "0"' in html
    assert 'body[data-overlay="off"] #panel { display: none; }' in html


def test_waiting_samples_no_confidence():
    v = build_panel_view(_tracking(waiting_for_start=True), now=0.0)
    assert v.confidence_level == "none"


# ---------------------------------------------------------------- 確信度
@pytest.mark.parametrize("conf, level", [
    (0.61, "good"), (0.6, "mid"), (0.41, "mid"), (0.4, "low"), (0.0, "low"),
])
def test_confidence_color_breakpoints(conf, level):
    v = build_panel_view(_tracking(display_confidence=conf), now=0.0)
    assert v.confidence_level == level


def test_confidence_refreshes_once_per_second():
    # 毎フレームの確信度で状態（と顔）がパタパタしないよう、1 秒ごとに採り直す
    v0 = build_panel_view(_tracking(display_confidence=0.8), now=10.0)
    v1 = build_panel_view(_tracking(display_confidence=0.3), now=10.9, last=v0)
    assert (v1.confidence_level, v1.status_level) == ("good", "tracking")
    v2 = build_panel_view(_tracking(display_confidence=0.3), now=11.0, last=v1)
    assert (v2.confidence_level, v2.status_level) == ("low", "checking")


def test_confidence_samples_immediately_after_waiting():
    waiting = build_panel_view(_tracking(waiting_for_start=True), now=10.0)
    v = build_panel_view(_tracking(display_confidence=0.8), now=10.2, last=waiting)
    assert v.confidence_level == "good"


# ---------------------------------------------------------------- 人が調整！
def test_manual_flash_lasts_about_a_second():
    state = _tracking(manual_adjust_at=100.0)
    assert build_panel_view(state, now=100.5).manual
    assert not build_panel_view(state, now=101.0).manual
    assert not build_panel_view(_tracking(), now=100.5).manual


# ---------------------------------------------------------------- モニター選択
LAPTOP = {"left": 0, "top": 0, "isPrimary": True, "isInternal": True}
PROJECTOR = {"left": 1707, "top": 0, "isPrimary": False, "isInternal": False}


def test_single_screen_does_not_go_fullscreen():
    assert pick_presentation_screen([LAPTOP]) is None


def test_picks_external_screen():
    assert pick_presentation_screen([LAPTOP, PROJECTOR]) is PROJECTOR


def test_external_screen_made_primary_still_wins_over_laptop():
    laptop = {**LAPTOP, "isPrimary": False}
    projector = {**PROJECTOR, "isPrimary": True}
    assert pick_presentation_screen([laptop, projector]) is projector


def test_two_external_screens_pick_non_primary():
    main = {**PROJECTOR, "isPrimary": True, "left": 0}
    assert pick_presentation_screen([main, PROJECTOR]) is PROJECTOR


def test_unknown_internal_falls_back_to_non_primary():
    a = {"left": 0, "isPrimary": True}
    b = {"left": 1920, "isPrimary": False}
    assert pick_presentation_screen([a, b]) is b


# ---------------------------------------------------------------- embed URL
EMBED = "/embed?rm=minimal&start=false&loop=false"


@pytest.mark.parametrize("url, expected", [
    ("https://docs.google.com/presentation/d/AbC_1-x/present",
     "https://docs.google.com/presentation/d/AbC_1-x" + EMBED),
    ("https://docs.google.com/presentation/d/AbC_1-x/edit?usp=sharing#slide=id.p",
     "https://docs.google.com/presentation/d/AbC_1-x" + EMBED),
    ("https://docs.google.com/presentation/d/e/2PACX-1vQ/pub?start=false",
     "https://docs.google.com/presentation/d/e/2PACX-1vQ" + EMBED),
])
def test_to_embed_url(url, expected):
    assert to_embed_url(url) == expected


@pytest.mark.parametrize("url", ["", "https://example.com/slides", "not a url"])
def test_to_embed_url_rejects_non_slides(url):
    with pytest.raises(ValueError):
        to_embed_url(url)


# ------------------------------------------------- 楽章ごとのデッキ
DECK = "https://docs.google.com/presentation/d/{}/edit"


def _mv(slide_url=None, video=False):
    m = {"triggers": [{"measure": 1, "video": "a.mp4"} if video else {"measure": 1}]}
    if slide_url:
        m["slide_url"] = slide_url
    return m


def test_resolve_decks_falls_back_to_default():
    decks, index = resolve_decks([_mv(), _mv(DECK.format("B"))], DECK.format("A"))
    assert decks == [to_embed_url(DECK.format("A")), to_embed_url(DECK.format("B"))]
    assert index == [0, 1]


def test_resolve_decks_shares_one_deck_across_url_forms():
    # 同じデッキの /edit と /present は 1 つの iframe を共有する（ページ位置を引き継ぐ）
    present = "https://docs.google.com/presentation/d/A/present"
    decks, index = resolve_decks([_mv(DECK.format("A")), _mv(present), _mv()], None)
    assert decks == [to_embed_url(present)]
    assert index == [0, 0, None]


def test_resolve_decks_skips_video_movements():
    decks, index = resolve_decks([_mv(video=True), _mv()], DECK.format("A"))
    assert decks == [to_embed_url(DECK.format("A"))]
    assert index == [None, 0]


def test_resolve_decks_names_the_bad_movement():
    with pytest.raises(ValueError, match=r"movements\[1\]\.slide_url"):
        resolve_decks([_mv(), _mv("https://example.com/x")], DECK.format("A"))


# ------------------------------------------------ 確信度による状態の格下げ
def test_mid_confidence_shows_checking():
    v = build_panel_view(_tracking(display_confidence=0.5), now=0.0)
    assert (v.status, v.status_level) == ("確認中", "checking")


def test_low_confidence_becomes_lost_only_after_three_seconds():
    state = _tracking(display_confidence=0.1)
    v = build_panel_view(state, now=0.0)
    assert v.status_level == "checking"
    for now in (1.0, 2.0, 2.9):
        v = build_panel_view(state, now=now, last=v)
        assert v.status_level == "checking", now
    v = build_panel_view(state, now=3.0, last=v)
    assert (v.status, v.status_level) == ("見失い中", "lost")


def test_recovered_confidence_restarts_the_lost_timer():
    low, high = _tracking(display_confidence=0.1), _tracking(display_confidence=0.9)
    v = build_panel_view(low, now=0.0)
    v = build_panel_view(high, now=1.0, last=v)
    assert v.status_level == "tracking" and v.low_since is None
    v = build_panel_view(low, now=2.0, last=v)
    v = build_panel_view(low, now=4.0, last=v)
    assert v.status_level == "checking"
    v = build_panel_view(low, now=5.0, last=v)
    assert v.status_level == "lost"


def test_inertia_is_lost_immediately_regardless_of_confidence():
    v = build_panel_view(_tracking(is_in_inertia=True, display_confidence=0.9), now=0.0)
    assert v.status_level == "lost"


# ------------------------------------- resolve_status（両画面の共通判定）
# Issue #51 以降、操作コンソール（ui/gui_tkinter.py）もこの関数を呼ぶ。
# ここが両画面の表示基準の唯一の正本なので、直接テストしておく。


@pytest.mark.parametrize("over, conf_level, expected", [
    ({"waiting_for_start": True}, "none", "待機中"),
    ({"performance_ended": True}, "none", "待機中"),
    ({"is_locked_in": False}, "good", "曲を捕捉中"),
    ({"is_in_inertia": True}, "good", "見失い中"),
    ({"is_mismatched": True}, "good", "見失い中"),
    ({}, "mid", "確認中"),
    ({}, "good", "追随中"),
])
def test_resolve_status_labels(over, conf_level, expected):
    label, _level, _low = resolve_status(
        _tracking(**over), conf_level=conf_level, now=0.0
    )
    assert label == expected


def test_resolve_status_low_confidence_hysteresis():
    state = _tracking()
    label, _lvl, low_since = resolve_status(state, conf_level="low", now=100.0)
    assert label == "確認中" and low_since == 100.0

    label, _lvl, low_since = resolve_status(
        state, conf_level="low", now=100.0 + LOST_CONFIDENCE_SEC - 0.1,
        low_since=low_since,
    )
    assert label == "確認中"

    label, _lvl, _low = resolve_status(
        state, conf_level="low", now=100.0 + LOST_CONFIDENCE_SEC,
        low_since=low_since,
    )
    assert label == "見失い中"


def test_resolve_status_clears_the_hysteresis_when_confidence_recovers():
    # 復帰したら low_since を持ち越さない（次の落ち込みで即 見失い中 に
    # ならないようにするため）
    _label, _lvl, low_since = resolve_status(
        _tracking(), conf_level="good", now=100.0, low_since=50.0
    )
    assert low_since is None


def test_resolve_decks_skips_playback_movements():
    decks, index = resolve_decks([{"video": "m3.mp4"}, _mv()], DECK.format("A"))
    assert decks == [to_embed_url(DECK.format("A"))]
    assert index == [None, 0]


def test_resolve_decks_mixes_powerpoint_and_google(tmp_path):
    pptx = tmp_path / "m1.pptx"
    pptx.write_bytes(b"")
    decks, index = resolve_decks([_mv(str(pptx)), _mv(), _mv(str(pptx))], DECK.format("A"))
    assert decks == [str(pptx.resolve()), to_embed_url(DECK.format("A"))]
    assert index == [0, 1, 0]


def test_resolve_decks_names_the_missing_powerpoint(tmp_path):
    with pytest.raises(ValueError, match=r"movements\[0\]\.slide_url.*gone\.pptx"):
        resolve_decks([_mv(str(tmp_path / "gone.pptx"))], None)
