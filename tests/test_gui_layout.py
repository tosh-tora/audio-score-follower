#!/usr/bin/env python3
"""操作コンソールが 1200x800 の画面に収まることを機械的に守る（Issue #51）。

このリポジトリで実際に起きた劣化: フォントを「ピットから読めるように」
2 倍にした結果、ウィンドウが 1400x1000 を要求するようになり、1280x800 の
実機では最大化してもキーヒント行が下端で切れていた。見た目の調整は
目視でしか確認されないので、ここで寸法そのものを固定する。

高さが超えたらフォントを削るか行を減らす（gui_tkinter.py の
module docstring の予算表に従う）。数字だけ緩めると実機で切れる。
"""
from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")

# 本番で想定する最小の画面。ウィンドウ枠・タスクバーぶんは
# geometry 側の既定値 (_WINDOW_GEOMETRY) が吸収する。
SCREEN_W, SCREEN_H = 1200, 800

_MIC_WARNING = (
    "⚠ マイクのノイズ抑制が有効の可能性があります — Windows のサウンド設定で"
    "「オーディオの拡張」を無効にしてから起動し直してください"
)
_SLIDE_WARNING = (
    "⚠ Playwright の起動に失敗しました（スライド操作は無効）— "
    "ログを確認してください"
)


@pytest.fixture(scope="module")
def _tk_app():
    """One hidden Tk root for the module.

    Creating and destroying a Tk() per test is flaky on Windows (the 4th
    one intermittently fails with a TclError and silently skipped the
    assertions). Each test gets its own Toplevel instead — FollowerGUI
    only needs title/geometry/minsize/bind/after, which Toplevel has.
    """
    try:
        app = tk.Tk()
    except tk.TclError as exc:  # headless CI
        pytest.skip(f"no display: {exc}")
    app.withdraw()
    yield app
    app.destroy()


@pytest.fixture()
def root(_tk_app):
    win = tk.Toplevel(_tk_app)
    yield win
    win.destroy()


def _build(root, *, warnings: bool):
    from audio_score_follower.core.state_manager import AppState
    from audio_score_follower.ui.gui_tkinter import FollowerGUI

    state = AppState()
    state.set_movement(
        movement_id=1,
        xml_file="data/幻想交響曲_第4楽章_リピート削除.mxl",
        triggers=[{"measure": 1}, {"measure": 17}, {"measure": 48}],
        movement_number=1,
        total_movements=3,
        total_measures=178,
    )
    state.update_beat_measure(20.0, 128, 2.0)
    state.set_display_confidence(0.98)
    state.set_next_trigger(48)
    state.set_prev_trigger(17)
    state.set_mic_level(-42.3, False, True)
    state.set_silence_threshold(-55.0)
    if warnings:
        # 最悪ケース: 3 種の警告バナーが同時に出ている状態。
        state.set_mismatch(True)
        state.set_mic_effects_warning(_MIC_WARNING)
        state.set_slide_controller_warning(_SLIDE_WARNING)

    # ランチャー起動時のみ出る「初期画面へ」ボタンも込みで測る（最悪ケース）。
    gui = FollowerGUI(root, state, on_return_to_launcher=lambda: True)
    root.geometry(f"{SCREEN_W}x{SCREEN_H}")
    root.update_idletasks()
    gui.update_display()
    root.update_idletasks()
    return gui


@pytest.mark.parametrize("warnings", [False, True], ids=["clean", "all-warnings"])
def test_console_fits_a_1200x800_screen(root, warnings):
    _build(root, warnings=warnings)
    req_w, req_h = root.winfo_reqwidth(), root.winfo_reqheight()
    assert req_h <= SCREEN_H, (
        f"操作コンソールの必要高さが {req_h}px で {SCREEN_H}px を超えている"
        "（下端のキーヒントが切れる）。フォントを削るか行を減らすこと。"
    )
    assert req_w <= SCREEN_W, (
        f"操作コンソールの必要幅が {req_w}px で {SCREEN_W}px を超えている。"
    )


def test_minsize_stays_within_the_target_screen(root):
    _build(root, warnings=False)
    min_w, min_h = root.minsize()
    assert min_w <= SCREEN_W and min_h <= SCREEN_H, (
        f"minsize {min_w}x{min_h} が想定画面 {SCREEN_W}x{SCREEN_H} より大きい"
        "— 操作者がウィンドウを画面内に収められなくなる。"
    )


def test_labels_use_the_song_wording_not_movements(root):
    """Issue #51: 操作者向けの表示は「N曲目 / 全M曲」「次の曲」。"""
    gui = _build(root, warnings=False)
    assert gui.label_movement.cget("text") == "1曲目 / 全3曲（1楽章）"


def test_console_names_the_same_movement_as_the_audience_panel(root):
    # 第2楽章を飛ばす演奏会: 3 曲目は第4楽章（聴衆パネルと同じ config の id）
    gui = _build(root, warnings=False)
    gui.state.set_movement(movement_id=4, xml_file="x", triggers=[],
                           movement_number=3, total_movements=4)
    gui.update_display()
    assert gui.label_movement.cget("text") == "3曲目 / 全4曲（4楽章）"
    assert gui.label_next_movement.cget("text").startswith("次の曲:")


def test_both_trigger_markers_are_shown(root):
    """Issue #51: 「次のトリガー」に加えて「前のトリガー」も出す。"""
    gui = _build(root, warnings=False)
    assert "17" in gui.label_prev_trigger.cget("text")
    assert "48" in gui.label_next_trigger.cget("text")


def test_manual_adjustment_count_is_shown(root):
    gui = _build(root, warnings=False)
    assert gui.label_manual_count.cget("text") == "この曲 0 回\n全曲 0 回"
    gui.state.mark_manual_adjustment()
    gui.state.set_movement(movement_id=2, xml_file="x", triggers=[])
    gui.state.mark_manual_adjustment()
    gui.update_display()
    assert gui.label_manual_count.cget("text") == "この曲 1 回\n全曲 2 回"

    gui.state.set_playback(duration=60.0)
    gui.update_display()
    assert gui.label_manual_count.cget("text") == "この曲 --\n全曲 2 回"


def test_return_to_launcher_button_is_disabled_while_performing(root):
    """「初期画面へ」は演奏中（開始押下後〜終了押下前）だけ押せない。"""
    gui = _build(root, warnings=False)  # set_movement 済み・待機フラグなし = 演奏中
    assert str(gui.button_launcher.cget("state")) == tk.DISABLED

    gui.state.set_performance_ended(True)
    gui.update_display()
    assert str(gui.button_launcher.cget("state")) == tk.NORMAL

    gui.state.set_performance_ended(False)
    gui.state.set_waiting_for_start(True)
    gui.update_display()
    assert str(gui.button_launcher.cget("state")) == tk.NORMAL


def test_return_to_launcher_button_is_absent_in_cli_mode(root):
    from audio_score_follower.core.state_manager import AppState
    from audio_score_follower.ui.gui_tkinter import FollowerGUI

    gui = FollowerGUI(root, AppState())
    assert gui.button_launcher is None


def test_prev_trigger_defaults_to_the_opening_measure(root):
    from audio_score_follower.core.state_manager import AppState
    from audio_score_follower.ui.gui_tkinter import FollowerGUI

    state = AppState()
    gui = FollowerGUI(root, state)
    gui.update_display()
    assert gui.label_prev_trigger.cget("text") == "前: 1 小節目"


# ------------------------------------------- 聴衆画面との表示基準の一致
# Issue #51: 操作コンソールが「追随中」と言っている隣で、聴衆画面が
# 「見失い中」を出している状態を作らない。判定は resolve_status に一本化
# したので、ここではラベルが実際に一致することを固定する。

_STATES = {
    "waiting": {"waiting_for_start": True},
    "ended": {"performance_ended": True},
    "acquiring": {"is_locked_in": False},
    "inertia": {"is_locked_in": True, "is_in_inertia": True},
    "mismatch": {"is_locked_in": True, "is_mismatched": True},
    "low-conf": {"is_locked_in": True, "display_confidence": 0.1},
    "mid-conf": {"is_locked_in": True, "display_confidence": 0.5},
    "tracking": {"is_locked_in": True, "display_confidence": 0.9},
}


@pytest.mark.parametrize("name", sorted(_STATES))
def test_console_and_audience_show_the_same_status_word(root, name):
    from audio_score_follower.core.state_manager import AppState
    from audio_score_follower.ui.audience_panel import build_panel_view
    from audio_score_follower.ui.gui_tkinter import FollowerGUI

    snapshot = AppState().get_all()
    snapshot.update(measure=17, beat_in_measure=2.0, display_confidence=0.9)
    snapshot.update(_STATES[name])

    audience = build_panel_view(snapshot, now=0.0)

    gui = FollowerGUI(root, AppState())
    gui._render_follower_mode(snapshot)
    console = gui.label_mode.cget("text")

    assert audience.status in console, (
        f"{name}: 聴衆画面は {audience.status!r} なのに操作コンソールは "
        f"{console!r} — 表示基準がずれている"
    )


def test_console_adds_operator_detail_without_rewording_the_status(root):
    """操作者向けの情報（復帰キー・慣性の残り）は括弧の中だけに足す。"""
    from audio_score_follower.core.state_manager import AppState
    from audio_score_follower.ui.gui_tkinter import FollowerGUI

    snapshot = AppState().get_all()
    snapshot.update(
        is_locked_in=True, is_in_inertia=True,
        inertia_elapsed_sec=3.7, inertia_cap_sec=10.0, display_confidence=0.9,
    )
    gui = FollowerGUI(root, AppState())
    gui._render_follower_mode(snapshot)
    text = gui.label_mode.cget("text")
    assert "見失い中" in text and "慣性進行中" in text and "6.3s" in text


def test_low_confidence_needs_the_hysteresis_before_it_says_lost(root, monkeypatch):
    """低確信度の一瞬の落ち込みでいきなり「見失い中」にしない（3 秒持続）。"""
    from audio_score_follower.core.state_manager import AppState
    from audio_score_follower.ui import gui_tkinter

    snapshot = AppState().get_all()
    snapshot.update(is_locked_in=True, display_confidence=0.1)

    clock = {"t": 100.0}
    monkeypatch.setattr(gui_tkinter.time, "monotonic", lambda: clock["t"])

    gui = gui_tkinter.FollowerGUI(root, AppState())
    gui._render_follower_mode(snapshot)
    assert "確認中" in gui.label_mode.cget("text")

    clock["t"] += 3.0
    gui._render_follower_mode(snapshot)
    assert "見失い中" in gui.label_mode.cget("text")


# ------------------------------------------------------ 起動ランチャー
# 固定 760x840 の geometry に対して中身が幅 ~950px を要求し、右端（無音
# 測定マージン欄など）が黙って切れていた。ランチャーは要求サイズで開く
# ので、要求サイズそのものを想定画面に収める。

_LONG_DEVICE = "マイク配列 (Realtek(R) Audio) — 非常に長いデバイス名 " * 3


def _build_launcher(root, tmp_path, monkeypatch):
    from audio_score_follower.ui import launcher

    monkeypatch.setattr(
        launcher, "list_input_devices",
        lambda: [(i, _LONG_DEVICE, f"{i}: {_LONG_DEVICE} [MME]") for i in range(3)],
    )
    monkeypatch.setattr(
        launcher, "list_output_devices_wasapi",
        lambda: [(9, _LONG_DEVICE, f"9: {_LONG_DEVICE} [WASAPI]")],
    )
    # 空の config_dir → エラー行が出る状態（最悪ケースの 1 つ）
    return launcher._LauncherWindow(root, tmp_path)


def _long_movement_rows(n):
    from audio_score_follower.launch_options import MovementRow

    long_path = "C:/" + "very_long_directory_name/" * 6 + "recording.mp3"
    return [
        MovementRow(
            label=f"{i}: 幻想交響曲{i}_リピート削除_とても長い楽譜ファイル名",
            slide_url="https://docs.google.com/presentation/d/" + "x" * 44 + "/edit?usp=sharing",
            input_wav=long_path,
        )
        for i in range(1, n + 1)
    ]


def test_launcher_fits_the_target_screen_in_the_worst_case(root, tmp_path, monkeypatch):
    win = _build_launcher(root, tmp_path, monkeypatch)
    # 楽章表: 画面に収める上限（_MAX_VISIBLE_MOVEMENTS = 5）を長い値で埋める。
    # config エラー行と楽章表は同時に出ない（エラー時は表を空にする）ので、
    # 表を出すときはエラー行を消す。
    win._show_movement_rows(_long_movement_rows(5))
    win.label_config_error.configure(text="")
    win.label_config_error.grid_remove()
    # 実際に出る文言のうち最長のもの（mic_effects_probe.headline_ja /
    # _finish_measure）を長いデバイス名で出す。
    win.label_nc.configure(text=(
        f"⚠ ノイズ抑制ソフトの仮想マイクの可能性があります（{_LONG_DEVICE}）"
        "— 物理マイクを直接選択してください"
    ))
    win.label_nc.grid()
    win.button_open_sound_settings.pack(side="left", padx=(8, 0))
    win.label_measure.configure(text=(
        "閾値を -48.3 dBFS に設定しました (中央値 -52.1 / p10 -55.9 / "
        "マージン +2.0 / n=1200)"
    ))
    win.var_config.set("C:/" + "very_long_directory_name/" * 8 + "config.json")
    root.update_idletasks()

    req_w, req_h = root.winfo_reqwidth(), root.winfo_reqheight()
    assert req_w <= SCREEN_W, f"ランチャーの必要幅 {req_w}px が {SCREEN_W}px を超える"
    # タイトルバー・タスクバーぶんの余白を残す
    assert req_h <= SCREEN_H - 40, f"ランチャーの必要高さ {req_h}px が画面に収まらない"


def test_every_launcher_help_badge_has_text(root, tmp_path, monkeypatch):
    from audio_score_follower.ui import launcher

    _build_launcher(root, tmp_path, monkeypatch)
    assert all(text.strip() for text in launcher._HELP.values())


def test_tooltip_shows_on_hover_and_hides_on_leave(root):
    from audio_score_follower.ui.common import Tooltip

    button = tk.Button(root, text="x")
    button.pack()
    root.update_idletasks()
    tip = Tooltip(button, "説明", delay_ms=0)
    tip.show()
    assert tip.tip is not None and tip.tip.winfo_exists()
    tip.hide()
    assert tip.tip is None
    tip.toggle()
    assert tip.tip is not None
    tip.toggle()
    assert tip.tip is None


# ------------------------------------------------------ デバイス再検出
# PortAudio は初期化時のデバイス一覧をキャッシュするので、ランチャー起動後に
# 挿した USB I/F は「再検出」(terminate/initialize) まで一覧に出ない。

def _rescan_with(win, monkeypatch, mic_devices, loop_devices=None):
    from audio_score_follower.ui import launcher

    monkeypatch.setattr(launcher, "reinitialize_portaudio", lambda: None)
    monkeypatch.setattr(launcher, "list_input_devices", lambda: mic_devices)
    if loop_devices is not None:
        monkeypatch.setattr(launcher, "list_output_devices_wasapi", lambda: loop_devices)
    win._on_rescan_devices()


def test_rescan_adds_new_device_and_keeps_selection_by_name(root, tmp_path, monkeypatch):
    win = _build_launcher(root, tmp_path, monkeypatch)
    win.pick_mic.restore(1, _LONG_DEVICE)
    # USB I/F を挿すと Windows はインデックスを振り直す
    _rescan_with(win, monkeypatch, [
        (0, "USB Audio I/F", "0: USB Audio I/F [MME]"),
        (5, _LONG_DEVICE, f"5: {_LONG_DEVICE} [MME]"),
    ])
    assert win.pick_mic.value() == 5
    assert "USB Audio I/F" in "".join(win.pick_mic.widget.cget("values"))
    assert "再検出しました" in win.label_devices.cget("text")


def test_rescan_reports_when_selected_device_disappeared(root, tmp_path, monkeypatch):
    win = _build_launcher(root, tmp_path, monkeypatch)
    win.pick_mic.restore(1, _LONG_DEVICE)
    _rescan_with(win, monkeypatch, [(0, "Other Mic", "0: Other Mic [MME]")])
    assert win.pick_mic.value() is None
    assert "見つかりません" in win.label_devices.cget("text")


def test_rescan_switches_between_entry_fallback_and_combobox(root, tmp_path, monkeypatch):
    from tkinter import ttk

    win = _build_launcher(root, tmp_path, monkeypatch)
    _rescan_with(win, monkeypatch, [], [])
    assert isinstance(win.pick_mic.widget, ttk.Entry)
    assert win.pick_mic.value() is None
    assert "取得できませんでした" in win.label_devices.cget("text")

    _rescan_with(win, monkeypatch, [(2, "Mic", "2: Mic [MME]")],
                 [(9, "Spk", "9: Spk [WASAPI]")])
    assert isinstance(win.pick_mic.widget, ttk.Combobox)
    assert win.pick_mic.widget.grid_info()["row"] == 0


def test_rescan_aborts_running_measurement(root, tmp_path, monkeypatch):
    win = _build_launcher(root, tmp_path, monkeypatch)
    stopped = []
    win._measure_monitor = type("M", (), {"stop": lambda self: stopped.append(1)})()
    _rescan_with(win, monkeypatch, [(0, "Mic", "0: Mic [MME]")])
    assert stopped == [1] and win._measure_monitor is None


def test_movement_table_scrolls_beyond_five_movements(root, tmp_path, monkeypatch):
    # 6 楽章以上は表をスクロールさせ、ウィンドウの高さは 5 楽章のときと同じに保つ
    win = _build_launcher(root, tmp_path, monkeypatch)
    win._show_movement_rows(_long_movement_rows(5))
    root.update_idletasks()
    five = root.winfo_reqheight()
    win._show_movement_rows(_long_movement_rows(9))
    root.update_idletasks()
    assert abs(root.winfo_reqheight() - five) <= 4
    assert any(isinstance(w, tk.Canvas) for w in win.frm_movements.winfo_children())
    assert len(win._collect_movement_rows()) == 9


def test_movement_wav_fields_follow_the_input_source(root, tmp_path, monkeypatch):
    from audio_score_follower.launch_options import INPUT_SOURCE_MIC, INPUT_SOURCE_WAV

    win = _build_launcher(root, tmp_path, monkeypatch)
    win._show_movement_rows(_long_movement_rows(2))
    win.var_source.set(INPUT_SOURCE_MIC)
    win._on_source_changed()
    assert all(str(w.cget("state")) == "disabled" for w in win._movement_wav_widgets)
    win.var_source.set(INPUT_SOURCE_WAV)
    win._on_source_changed()
    assert all(str(w.cget("state")) == "normal" for w in win._movement_wav_widgets)


def test_config_error_clears_the_movement_table(root, tmp_path, monkeypatch):
    # 読めない config に切り替えたら前の config の楽章を残さない（残すと別 config に保存される）
    win = _build_launcher(root, tmp_path, monkeypatch)
    win._show_movement_rows(_long_movement_rows(3))
    win._set_config_error("broken.json: JSON 構文エラー")
    assert win._collect_movement_rows() == []


def test_launcher_fits_with_a_playback_row(root, tmp_path, monkeypatch):
    # 動画再生の楽章の行は、スライド URL 欄のセルに動画パス＋「参照…」が入る
    from audio_score_follower.launch_options import MovementRow

    win = _build_launcher(root, tmp_path, monkeypatch)
    rows = _long_movement_rows(4)
    long_video = "C:/" + "very_long_directory_name/" * 6 + "幻想3_全編.mp4"
    rows.insert(1, MovementRow(
        label="3: 動画 幻想3_全編_とても長い動画ファイル名", input_wav=rows[0].input_wav,
        is_video=True, is_playback=True, video=long_video,
    ))
    win._show_movement_rows(rows)
    win.label_config_error.configure(text="")
    win.label_config_error.grid_remove()
    root.update_idletasks()
    assert root.winfo_reqwidth() <= SCREEN_W
    assert root.winfo_reqheight() <= SCREEN_H - 40
    collected = win._collect_movement_rows()[1]
    assert (collected.video, collected.input_wav) == (long_video, rows[0].input_wav)


# ------------------------------------------------------ スライド内容カード

@pytest.mark.parametrize("warnings", [False, True], ids=["clean", "all-warnings"])
def test_long_slide_text_is_cut_instead_of_growing_the_console(root, warnings):
    gui = _build(root, warnings=warnings)
    root.update()  # カードの実寸は、ウィンドウが表示されるまで 1px
    gui.state.set_movement(
        movement_id=1, xml_file="x", movement_number=1, total_movements=1,
        triggers=[{"measure": 1, "note": "長い解説" * 200}, {"measure": 2, "note": "次" * 800}],
    )
    gui.state.set_last_fired(1)
    if warnings:
        gui.state.set_mismatch(True)
    gui.update_display()
    root.update_idletasks()
    assert root.winfo_reqheight() <= SCREEN_H and root.winfo_reqwidth() <= SCREEN_W
    for heading, label in gui._slide_rows:
        assert label.cget("text").endswith("…")
        assert label.winfo_reqheight() <= label.winfo_height()
        assert label.winfo_reqwidth() <= label.winfo_width()


def test_slide_card_shows_the_current_and_next_text(root):
    gui = _build(root, warnings=False)
    root.update()
    gui.state.set_movement(
        movement_id=1, xml_file="x", triggers=[{"measure": 9, "note": "解説"}],
        total_movements=2, opening_slide="第1楽章", next_opening_slide="第4楽章",
    )
    gui.update_display()
    assert [l.cget("text") for _, l in gui._slide_rows] == ["第1楽章", "解説"]
    gui.state.set_last_fired(9)
    gui.update_display()
    assert [l.cget("text") for _, l in gui._slide_rows] == ["解説", "第4楽章"]
    assert gui._slide_rows[1][0].cget("text") == "次の曲（2曲目）"
