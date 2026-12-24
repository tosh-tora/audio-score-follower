#!/usr/bin/env python3
"""ui/launcher.py - Startup launcher GUI.

Shown when ``python -m audio_score_follower.main`` (or ``asf-follow``)
is invoked WITHOUT a config argument. Lets the operator pick the config
file and all CLI-equivalent runtime options, persists the selections
back into the chosen config.json (``settings.launcher`` block + the
flat device/tuning keys), then returns a validated LaunchOptions for
main() to construct the app from.

Runs on its own ``tk.Tk()`` root which is destroyed before returning,
so AudioScoreFollowerApp can create its own root afterwards.
"""

from __future__ import annotations

import logging
import math
import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from audio_score_follower.config.loader import is_powerpoint_path
from audio_score_follower.launch_options import (
    DEFAULT_SILENCE_MARGIN_DB,
    DEFAULT_SILENCE_THRESHOLD_DB,
    INPUT_SOURCE_LOOPBACK,
    INPUT_SOURCE_MIC,
    INPUT_SOURCE_WAV,
    LaunchOptions,
    MovementRow,
    coerce_device,
    compute_silence_threshold,
    default_config_dir,
    read_launcher_settings,
    read_movement_rows,
    rematch_device,
    save_launcher_settings,
    validate,
)
from audio_score_follower.core.mic_effects_probe import (
    SOUND_SETTINGS_URI,
    probe_capture_effects,
)
from audio_score_follower.ui.common import apply_base_style, attach_help, help_icon

logger = logging.getLogger(__name__)

# No fixed geometry: the window takes its requested size so rows that
# appear later (NC result, sound-settings button, errors) grow it instead
# of being clipped. A fixed 760x840 once hid the right ~200px of the form.
# Sizes are in points ("p") so they scale with the fonts on high-DPI
# screens — raw pixels made the label column overlap its controls at 200%.
# Long status texts wrap so the requested width stays bounded: full-width
# rows vs. rows that start at the control column.
_WRAP_FULL = "520p"
_WRAP_FIELD = "380p"
# Aligns the label column across sections (widest: the loopback radio).
_LABEL_COL_MINSIZE = "165p"
_DEFAULT_DEVICE_LABEL = "既定のデバイス"
_ENUM_FAILED_TEXT = "デバイス一覧を取得できませんでした — 番号または名前を直接入力してください"
_MEASURE_IDLE_TEXT = "未測定 — 本番前にステージが無音の状態で測定してください"
_HINT_FG = "#777"
# Movement-table rows guaranteed to fit the 1280x800 budget; a longer
# config scrolls the table instead of growing the window off-screen.
_MAX_VISIBLE_MOVEMENTS = 5

# Hover/click explanations for each setting ("?" badge + the label itself).
# What the setting does and when to touch it — the numbers behind the
# defaults live in docs/calibration.md, CLI/config mapping in README.md.
_HELP = {
    "config": (
        "追随に使う設定ファイル（楽譜・ビルド結果・トリガ定義）。\n"
        "config/内のJSONを最近使った順に並べています。ここでの選択内容は"
        "［開始］時にこのconfigに保存され、次回また復元されます。"
    ),
    "mic": (
        "本番の標準モード。選んだマイクの音で演奏を追随します。\n"
        "無音測定・ノイズキャンセル検知も常にこのマイクで行います。"
        "（CLI:既定/ settings.mic_device）"
    ),
    "rescan": (
        "ランチャー起動後に抜き差ししたマイク・オーディオI/Fを一覧に反映します。"
        "選択中のデバイスは名前で引き継ぎます（ループバック一覧も更新）。"
    ),
    "loopback": (
        "PCが再生している音（YouTube・DAWなど）をそのまま取り込んで追随します。"
        "リハーサルや動作確認用。Windows (WASAPI)専用です。\n"
        "無音判定は使われません。（CLI: --loopback / --loopback-device）"
    ),
    "wav": (
        "録音ファイルを入力にして追随します。別演奏でのカバレッジ確認用。\n"
        "音源は楽章ごとに下の楽章表で指定します（N で次の楽章へ移るとその楽章の音源に切り替わる）。\n"
        "無音判定は使われません。（CLI: --input-wav は全楽章に同じ音源を使う）"
    ),
    "play_audio": (
        "音源ファイルを追随と同時にスピーカーで再生します。"
        "耳で追随のずれを確かめたいときに。（CLI: --play-audio）"
    ),
    "movements": (
        "configの楽章ごとに、ページ送りするスライド（GoogleスライドのURL、またはPowerPointの.pptxファイル）と、"
        "音源ファイル入力のときに流す録音を指定します。［開始］でconfigの各楽章に保存されます。\n"
        "全デッキを起動時に読み込んでおくので、N で次の楽章へ移るとスライドも即座に切り替わります。"
        "同じスライドの楽章どうしは1つのデッキを続けて使います。\n"
        "スライド欄が空欄の楽章はドライラン（スライドを操作しない）。"
        "動画の楽章はスライドを使いません。\n"
        "動画再生の楽章（追随しない）はスライド欄に動画ファイルを指定します。"
        "音源欄の録音は、音源ファイル入力で「同時に再生する」のとき動画と一緒に流れます"
        "（空欄なら無音）。（CLI: --slide-url / --input-wav は全楽章共通）"
    ),
    "silence": (
        "マイク音量がこの値(dBFS)以下の間は追随を一時停止します"
        "（フェルマータ・休符・曲間で位置が流れないように）。\n"
        "マイクと会場の暗騒音で変わるためconfigには保存されません。"
        "本番のたびに［無音測定］で決めてください。起動後も操作画面の−/＋（↑/↓キー）で調整できます。"
    ),
    "measure": (
        "押すと測定開始、もう一度押すと終了（2秒以上）。ステージが無音"
        "（暗騒音だけ）の状態で測り、無音判定閾値を自動設定します。\n"
        "入力ソースに関係なく、マイク欄のデバイスで測定します。"
    ),
    "margin": (
        "無音測定で求めた閾値に足す余白(dB)。このconfigに保存されます。\n"
        "弱音の出だしで追随が始まりにくい会場では小さく（0や負も可）、"
        "客席の雑音で誤って動き出す会場では大きくします。"
    ),
    "nc": (
        "選択中のマイクにWindowsのノイズ抑制（オーディオの拡張）が"
        "掛かっていないか調べます。掛かっていると追随精度が黙って落ちます。\n"
        "検出されたら［サウンド設定を開く］から手動でオフにしてください。"
        "マイク内蔵のDSPや仮想マイクは完全には検出できません。"
    ),
    "cooldown": (
        "スライドを送ったあと、次の送りを受け付けるまでの最短間隔（秒）。"
        "近接したトリガの連続発火を防ぎます。（config: cooldown_seconds）"
    ),
    "verbose": "ログをDEBUGレベルで出力します。不具合の調査用。（CLI: -v）",
    "viz": (
        "特徴量と確信度の内訳をリアルタイム表示する別ウィンドウを開きます。"
        "追随の調子を詳しく見たいとき用で、本番では通常オフ。（CLI: --viz）"
    ),
    "status_overlay": (
        "聴衆向け画面の右下にベルリオーズの顔と追随状態を重ねて表示します。"
        "オフにするとスライドだけを表示します。（CLI: --no-status-overlay）"
    ),
    "build": (
        "楽譜(MusicXML)と参照演奏の録音から、追随に必要なデータと"
        "config.jsonを作成する画面を開きます。新しい曲を準備するときに使います。"
    ),
}
# Poll interval for the silence-threshold measurement. The monitor's RMS
# block is 1024/16000 ≈ 64ms, so 60ms samples each block roughly once.
_MEASURE_POLL_MS = 60


def _list_devices(
    channel_key: str, *, wasapi_only: bool, warn_label: str
) -> list[tuple[int, str, str]]:
    """Shared device enumerator behind the two public list_* wrappers.

    Returns (index, raw_name, display_label) tuples, or [] on any
    failure — PortAudio initialisation can be hostile (same defensive
    stance as AudioLevelMonitor); the launcher falls back to a
    manual-entry field in that case.
    """
    try:
        import sounddevice as sd

        hostapis = sd.query_hostapis()
        wasapi_ids = (
            {i for i, api in enumerate(hostapis) if "WASAPI" in api["name"].upper()}
            if wasapi_only
            else None
        )
        out = []
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get(channel_key, 0) <= 0:
                continue
            if wasapi_ids is not None and dev["hostapi"] not in wasapi_ids:
                continue
            if wasapi_only:
                api = "WASAPI"
            else:
                api = hostapis[dev["hostapi"]]["name"] if hostapis else "?"
            out.append((idx, dev["name"], f"{idx}: {dev['name']} [{api}]"))
        return out
    except BaseException as exc:  # noqa: BLE001
        logger.warning("%s device enumeration failed: %s", warn_label, exc)
        return []


def reinitialize_portaudio() -> None:
    """Make the next query_devices() see hot-plugged devices.

    PortAudio snapshots the device list at Pa_Initialize, so a USB I/F
    plugged in after the launcher opened stays invisible until a
    terminate/initialize cycle. sounddevice has no public API for this;
    _terminate/_initialize is its documented-in-issues idiom. Every
    stream must be closed first (terminate invalidates open streams).
    """
    try:
        import sounddevice as sd

        sd._terminate()
        sd._initialize()
    except BaseException as exc:  # noqa: BLE001
        logger.warning("PortAudio re-initialisation failed: %s", exc)


def list_input_devices() -> list[tuple[int, str, str]]:
    """Enumerate input-capable devices as (index, raw_name, display_label)."""
    return _list_devices("max_input_channels", wasapi_only=False, warn_label="Input")


def list_output_devices_wasapi() -> list[tuple[int, str, str]]:
    """Enumerate WASAPI output devices (loopback capture sources).

    Loopback capture is a WASAPI-only feature, so other host APIs
    (MME/DirectSound duplicates of the same hardware) are filtered out.
    """
    return _list_devices("max_output_channels", wasapi_only=True, warn_label="Output")


class _DevicePicker:
    """Combobox over an enumerated device list, or a manual Entry fallback.

    value() returns None (default device), an int index, or a name/index
    string typed into the fallback entry (run through coerce_device).
    """

    def __init__(
        self,
        parent: tk.Widget,
        devices: list[tuple[int, str, str]],
        default_label: str,
    ) -> None:
        self._parent = parent
        self._var = tk.StringVar()
        self._default_label = default_label
        self._enabled = True
        self._create_widget(devices)
        if devices:
            self._var.set(default_label)

    def _create_widget(self, devices: list[tuple[int, str, str]]) -> None:
        self.devices = devices
        self._fallback = not devices
        if devices:
            labels = [self._default_label] + [label for _, _, label in devices]
            self.widget: tk.Widget = ttk.Combobox(
                self._parent, textvariable=self._var, values=labels,
                state="readonly", width=52,
            )
        else:
            self.widget = ttk.Entry(self._parent, textvariable=self._var, width=54)

    def value(self):
        if self._fallback:
            text = self._var.get().strip()
            return coerce_device(text) if text else None
        sel = self._var.get()
        if sel == self._default_label:
            return None
        for idx, _, label in self.devices:
            if label == sel:
                return idx
        return None

    def selected_name(self) -> Optional[str]:
        """Raw device name of the current selection (for persistence)."""
        val = self.value()
        if isinstance(val, int):
            for idx, name, _ in self.devices:
                if idx == val:
                    return name
        return None

    def restore(self, stored_device, stored_name: Optional[str]) -> None:
        if self._fallback:
            self._var.set("" if stored_device is None else str(stored_device))
            return
        if isinstance(stored_device, str):
            # Device persisted by name (hand-edited config): match by name.
            stored_name = stored_name or stored_device
            stored_device = None
        idx = rematch_device(
            stored_device, stored_name,
            [(i, n) for i, n, _ in self.devices],
        )
        if idx is None:
            self._var.set(self._default_label)
            return
        for i, _, label in self.devices:
            if i == idx:
                self._var.set(label)
                return
        self._var.set(self._default_label)

    def set_devices(self, devices: list[tuple[int, str, str]]) -> bool:
        """Swap in a fresh enumeration, keeping the selection by name.

        Returns False when a concrete device was selected and is gone
        (selection fell back to the default) so the caller can say so —
        silently recording from the OS default mic is the failure mode
        that matters on stage.
        """
        stored_device, stored_name = self.value(), self.selected_name()
        if self._fallback != (not devices):
            # Entry <-> Combobox: rebuild in the same grid cell.
            grid = self.widget.grid_info()
            self.widget.destroy()
            self._create_widget(devices)
            grid.pop("in", None)
            self.widget.grid(**grid)
            self.set_enabled(self._enabled)
        else:
            self.devices = devices
            if devices:
                self.widget.configure(
                    values=[self._default_label] + [lbl for _, _, lbl in devices]
                )
        if self._fallback or stored_device is None:
            # restore() also clears a stale Combobox label out of the Entry.
            self.restore(stored_device, stored_name)
            return True
        self.restore(stored_device, stored_name)
        return isinstance(self.value(), int)

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = enabled
        if self._fallback:
            self.widget.configure(state="normal" if enabled else "disabled")
        else:
            self.widget.configure(state="readonly" if enabled else "disabled")


def _ellipsize(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class _LauncherWindow:
    def __init__(self, root: tk.Tk, config_dir: Path) -> None:
        self.root = root
        self.config_dir = config_dir
        self.result: Optional[LaunchOptions] = None

        root.title("audio-score-follower ランチャー")
        self._font, self._font_small = apply_base_style(root)

        self._config_paths: list[Path] = []
        # Silence-threshold measurement state: the monitor is non-None
        # only while a measurement is running.
        self._measure_monitor = None
        self._measure_samples: list[float] = []
        self._build_widgets()
        self._refresh_config_list()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())
        root.protocol("WM_DELETE_WINDOW", self._on_cancel)

    # ------------------------------------------------------------ widgets
    def _section(self, body: ttk.Frame, title: str) -> ttk.LabelFrame:
        frm = ttk.LabelFrame(body, text=title, padding=(10, 2, 10, 6))
        frm.pack(fill="x", pady=(0, 4))
        frm.columnconfigure(0, minsize=_LABEL_COL_MINSIZE)
        frm.columnconfigure(1, weight=1)
        return frm

    def _help(self, parent: tk.Widget, row: int, key: str, *targets: tk.Widget) -> None:
        """Place the "?" badge in the last column and hover-help on targets."""
        help_icon(parent, _HELP[key]).grid(row=row, column=3, sticky="e", padx=(6, 0))
        attach_help(_HELP[key], *targets)

    def _hint(self, parent: tk.Widget, text: str = "") -> ttk.Label:
        return ttk.Label(
            parent, text=text, foreground=_HINT_FG, font=self._font_small,
            wraplength=_WRAP_FIELD, justify="left",
        )

    def _spin_cell(
        self, parent: tk.Widget, row: int, var: tk.StringVar, unit: str,
        from_: float, to: float, increment: float,
    ) -> ttk.Frame:
        cell = ttk.Frame(parent)
        cell.grid(row=row, column=1, sticky="w", pady=1)
        ttk.Spinbox(
            cell, textvariable=var, from_=from_, to=to, increment=increment, width=8,
        ).pack(side="left")
        ttk.Label(cell, text=unit).pack(side="left", padx=(6, 0))
        return cell

    def _build_widgets(self) -> None:
        # Vertical budget: the whole form must fit a 1280x800 screen
        # (tests/test_gui_layout.py). Add rows to an existing section
        # rather than a new section — each LabelFrame costs ~45px.
        row_pad = {"pady": 1}
        body = ttk.Frame(self.root, padding=(16, 10, 16, 12))
        body.pack(fill="both", expand=True)

        # --- config file -------------------------------------------------
        frm_cfg = self._section(body, "設定ファイル")
        self.var_config = tk.StringVar()
        self.combo_config = ttk.Combobox(
            frm_cfg, textvariable=self.var_config, state="readonly", width=40
        )
        self.combo_config.grid(row=0, column=0, columnspan=2, sticky="we", **row_pad)
        self.combo_config.bind("<<ComboboxSelected>>", self._on_config_selected)
        ttk.Button(frm_cfg, text="参照…", command=self._on_browse_config).grid(
            row=0, column=2, sticky="we", padx=(6, 0), **row_pad
        )
        self._help(frm_cfg, 0, "config", self.combo_config)
        self.label_config_error = ttk.Label(
            frm_cfg, text="", foreground="#c00", font=self._font_small,
            wraplength=_WRAP_FULL, justify="left",
        )
        self.label_config_error.grid(row=1, column=0, columnspan=4, sticky="w")
        self.label_config_error.grid_remove()  # shown by _set_config_error

        # --- input source ------------------------------------------------
        frm_src = self._section(body, "入力ソース")
        self.var_source = tk.StringVar(value=INPUT_SOURCE_MIC)

        radio_mic = ttk.Radiobutton(
            frm_src, text="マイク", variable=self.var_source,
            value=INPUT_SOURCE_MIC, command=self._on_source_changed,
        )
        radio_mic.grid(row=0, column=0, sticky="w", **row_pad)
        self.pick_mic = _DevicePicker(frm_src, list_input_devices(), _DEFAULT_DEVICE_LABEL)
        self.pick_mic.widget.grid(row=0, column=1, sticky="we", **row_pad)
        # Not tied to the input source (same reason as 無音測定 / NC check).
        self.button_rescan = ttk.Button(
            frm_src, text="再検出", command=self._on_rescan_devices
        )
        self.button_rescan.grid(row=0, column=2, sticky="we", padx=(6, 0), **row_pad)
        attach_help(_HELP["rescan"], self.button_rescan)
        self._help(frm_src, 0, "mic", radio_mic)

        radio_loop = ttk.Radiobutton(
            frm_src, text="ループバック (PC出力)", variable=self.var_source,
            value=INPUT_SOURCE_LOOPBACK, command=self._on_source_changed,
        )
        radio_loop.grid(row=1, column=0, sticky="w", **row_pad)
        self.pick_loopback = _DevicePicker(
            frm_src, list_output_devices_wasapi(), "既定の出力デバイス"
        )
        self.pick_loopback.widget.grid(
            row=1, column=1, columnspan=2, sticky="we", **row_pad
        )
        self._help(frm_src, 1, "loopback", radio_loop)

        radio_wav = ttk.Radiobutton(
            frm_src, text="音源ファイル", variable=self.var_source,
            value=INPUT_SOURCE_WAV, command=self._on_source_changed,
        )
        radio_wav.grid(row=2, column=0, sticky="w", **row_pad)
        # The file itself is per movement (movement table below); this row
        # only keeps the play-along toggle.
        self.var_play_audio = tk.BooleanVar(value=False)
        self.check_play_audio = ttk.Checkbutton(
            frm_src, text="同時に再生する（音源は下の楽章表で楽章ごとに指定）",
            variable=self.var_play_audio,
        )
        self.check_play_audio.grid(row=2, column=1, columnspan=2, sticky="w", **row_pad)
        self._help(frm_src, 2, "wav", radio_wav)
        attach_help(_HELP["play_audio"], self.check_play_audio)

        self.label_devices = ttk.Label(
            frm_src, text=_ENUM_FAILED_TEXT,
            foreground="#c60", font=self._font_small, wraplength=_WRAP_FULL,
        )
        self.label_devices.grid(row=3, column=0, columnspan=4, sticky="w", pady=(2, 0))
        if self.pick_mic.devices and self.pick_loopback.devices:
            self.label_devices.grid_remove()

        # --- silence gate / mic check -------------------------------------
        frm_sil = self._section(body, "無音検出・マイク確認")
        label_silence = ttk.Label(frm_sil, text="無音判定閾値")
        label_silence.grid(row=0, column=0, sticky="w", **row_pad)
        self.var_silence = tk.StringVar(value=str(DEFAULT_SILENCE_THRESHOLD_DB))
        self._spin_cell(frm_sil, 0, self.var_silence, "dBFS", -120.0, 0.0, 1.0)
        self.button_measure = ttk.Button(
            frm_sil, text="無音測定", command=self._on_toggle_measure
        )
        self.button_measure.grid(row=0, column=2, sticky="we", padx=(6, 0), **row_pad)
        self._help(frm_sil, 0, "silence", label_silence)
        attach_help(_HELP["measure"], self.button_measure)
        # Status line for the measurement (live level / result / errors).
        self.label_measure = self._hint(frm_sil, _MEASURE_IDLE_TEXT)
        self.label_measure.grid(row=1, column=1, columnspan=3, sticky="w")

        # 測定マージン (Issue #41): 無音測定の閾値式に足す余白。式は
        # median + (median - p10) + margin。会場で閾値が高すぎ/低すぎと
        # 感じたときに操作者が調整・保存できる。
        label_margin = ttk.Label(frm_sil, text="無音測定マージン")
        label_margin.grid(row=2, column=0, sticky="w", **row_pad)
        self.var_margin = tk.StringVar(value=str(DEFAULT_SILENCE_MARGIN_DB))
        self._spin_cell(frm_sil, 2, self.var_margin, "dB", -20.0, 20.0, 0.5)
        self._help(frm_sil, 2, "margin", label_margin)

        frm_nc = ttk.Frame(frm_sil)
        frm_nc.grid(row=4, column=0, columnspan=3, sticky="w", **row_pad)
        self.button_check_nc = ttk.Button(
            frm_nc, text="マイクのノイズキャンセル検知", command=self._on_check_nc
        )
        self.button_check_nc.pack(side="left")
        # Packed next to the check button only when NC is detected.
        self.button_open_sound_settings = ttk.Button(
            frm_nc, text="サウンド設定を開く", command=self._on_open_sound_settings,
        )
        self._nc_settings_button_visible = False
        self._help(frm_sil, 4, "nc", self.button_check_nc)
        self.label_nc = ttk.Label(
            frm_sil, text="", font=self._font_small, wraplength=_WRAP_FULL, justify="left",
        )
        self.label_nc.grid(row=5, column=0, columnspan=4, sticky="w")
        self.label_nc.grid_remove()  # shown once a check has run

        # --- slide / behaviour ---------------------------------------------
        frm_url = self._section(body, "楽章（スライド・音源）・動作")
        # One row per movement of the selected config, rebuilt on every
        # config selection (_show_movement_rows).
        self.frm_movements = ttk.Frame(frm_url)
        self.frm_movements.grid(row=0, column=0, columnspan=3, sticky="we", **row_pad)
        help_icon(frm_url, _HELP["movements"]).grid(row=0, column=3, sticky="ne", padx=(6, 0))
        self._movement_rows: list[MovementRow] = []
        self._movement_vars: list[tuple[tk.StringVar, tk.StringVar]] = []
        self._movement_wav_widgets: list[tk.Widget] = []
        self._show_movement_rows([])

        label_cooldown = ttk.Label(frm_url, text="トリガ間隔")
        label_cooldown.grid(row=2, column=0, sticky="w", **row_pad)
        self.var_cooldown = tk.StringVar(value="3.0")
        cell = self._spin_cell(frm_url, 2, self.var_cooldown, "秒", 0.0, 60.0, 0.5)
        self._help(frm_url, 2, "cooldown", label_cooldown)

        # The audience-overlay switch and the debug toggles share the
        # cooldown row (vertical budget: the movement table above takes up
        # to five rows); their "?" badges sit inline instead of in the
        # help column.
        frm_dbg = ttk.Frame(cell)
        frm_dbg.pack(side="left", padx=(32, 0))
        self.var_verbose = tk.BooleanVar(value=False)
        self.var_viz = tk.BooleanVar(value=False)
        self.var_status_overlay = tk.BooleanVar(value=True)
        for text, var, key in (
            ("聴衆画面に顔と状態", self.var_status_overlay, "status_overlay"),
            ("詳細ログ", self.var_verbose, "verbose"),
            ("特徴量・確信度モニタを開く", self.var_viz, "viz"),
        ):
            check = ttk.Checkbutton(frm_dbg, text=text, variable=var)
            check.pack(side="left")
            attach_help(_HELP[key], check)
            help_icon(frm_dbg, _HELP[key]).pack(side="left", padx=(4, 24))

        # --- buttons -------------------------------------------------------
        ttk.Separator(body).pack(fill="x", pady=(0, 8))
        frm_btn = ttk.Frame(body)
        frm_btn.pack(fill="x")
        ttk.Style(self.root).configure(
            "Start.TButton", font=(self._font[0], 12, "bold"), padding=(18, 4)
        )
        self.button_start = ttk.Button(
            frm_btn, text="開始", style="Start.TButton", command=self._on_start
        )
        self.button_start.pack(side="right")
        ttk.Button(frm_btn, text="キャンセル", command=self._on_cancel).pack(
            side="right", padx=(0, 8)
        )
        button_build = ttk.Button(
            frm_btn, text="オフラインビルドを作成…", command=self._on_open_build
        )
        button_build.pack(side="left")
        attach_help(_HELP["build"], button_build)
        self._hint(frm_btn, "ⓘ にマウスを載せると説明が出ます").pack(
            side="left", padx=(12, 0)
        )

        self._on_source_changed()

    # ------------------------------------------------------------ config list
    def _refresh_config_list(self) -> None:
        # mtime-descending: the launcher rewrites the config on every 開始,
        # so the most recently used config naturally sorts first (manual
        # edits also bump mtime — acceptable).
        try:
            paths = sorted(
                self.config_dir.glob("*.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
        except OSError:
            paths = []
        self._config_paths = paths
        self.combo_config["values"] = [str(p) for p in paths]
        if paths:
            self.var_config.set(str(paths[0]))
            self._on_config_selected()
        else:
            self._set_config_error(
                f"{self.config_dir}/ に JSON がありません。参照から選択してください"
            )
            self.button_start.configure(state="disabled")

    def _set_config_error(self, text: str) -> None:
        # Hidden while empty so the blank row does not eat vertical space.
        self.label_config_error.configure(text=text)
        if text:
            # No readable config, no movements: the table must not keep
            # the previous config's rows (they would be saved into this
            # one). This also keeps the error row and a full table from
            # ever sharing the 800px budget.
            self._show_movement_rows([])
            self.label_config_error.grid()
        else:
            self.label_config_error.grid_remove()

    def _current_config_path(self) -> Optional[Path]:
        raw = self.var_config.get().strip()
        return Path(raw) if raw else None

    def _on_browse_config(self) -> None:
        initial = str(self.config_dir) if self.config_dir.exists() else "."
        chosen = filedialog.askopenfilename(
            parent=self.root, title="設定ファイルを選択",
            initialdir=initial, filetypes=[("JSON", "*.json"), ("すべて", "*.*")],
        )
        if not chosen:
            return
        values = list(self.combo_config["values"])
        if chosen not in values:
            values.insert(0, chosen)
            self.combo_config["values"] = values
        self.var_config.set(chosen)
        self._on_config_selected()

    def _on_config_selected(self, _event=None) -> None:
        """Repopulate the whole form from the selected config's saved state."""
        path = self._current_config_path()
        if path is None:
            return
        try:
            saved = read_launcher_settings(path)
            rows = read_movement_rows(path)
        except (ValueError, OSError) as exc:
            self._set_config_error(f"{path.name}: {exc}")
            self.button_start.configure(state="disabled")
            return
        self._set_config_error("")
        self.button_start.configure(state="normal")

        self.var_source.set(saved["input_source"])
        self._show_movement_rows(rows)
        self.var_play_audio.set(bool(saved["play_audio"]))
        self.var_verbose.set(bool(saved["verbose"]))
        self.var_viz.set(bool(saved["viz"]))
        self.var_status_overlay.set(bool(saved["status_overlay"]))
        self.var_silence.set(str(saved["silence_threshold_db"]))
        self.var_margin.set(str(saved["silence_margin_db"]))
        self.var_cooldown.set(str(saved["cooldown_seconds"]))
        self.pick_mic.restore(saved["mic_device"], saved["mic_device_name"])
        self.pick_loopback.restore(
            saved["loopback_device"], saved["loopback_device_name"]
        )
        self._on_source_changed()

    # ------------------------------------------------------------ source state
    def _on_source_changed(self) -> None:
        src = self.var_source.get()
        self.pick_mic.set_enabled(src == INPUT_SOURCE_MIC)
        self.pick_loopback.set_enabled(src == INPUT_SOURCE_LOOPBACK)
        wav_state = "normal" if src == INPUT_SOURCE_WAV else "disabled"
        for widget in self._movement_wav_widgets:
            widget.configure(state=wav_state)
        self.check_play_audio.configure(state=wav_state)
        # 無音測定 stays enabled in every mode: the threshold is persisted
        # and applies whenever mic mode runs later, so the operator may
        # measure the hall while e.g. a wav-mode config is selected.
        # Measurement always captures from the mic picker's device.

    def _on_rescan_devices(self) -> None:
        # PortAudio terminate would pull the stream out from under a
        # running measurement, so end it first (no threshold applied).
        self._abort_measure()
        reinitialize_portaudio()
        mic_kept = self.pick_mic.set_devices(list_input_devices())
        loop_kept = self.pick_loopback.set_devices(list_output_devices_wasapi())
        self._on_source_changed()  # re-apply enabled state to rebuilt widgets

        lost = [
            label for label, kept in (("マイク", mic_kept), ("ループバック", loop_kept))
            if not kept
        ]
        if not self.pick_mic.devices or not self.pick_loopback.devices:
            text, color = _ENUM_FAILED_TEXT, "#c60"
        elif lost:
            text = (
                f"選択中の{'・'.join(lost)}デバイスが見つかりません — "
                "既定のデバイスに戻しました"
            )
            color = "#c00"
        else:
            text = (
                f"再検出しました（入力 {len(self.pick_mic.devices)} / "
                f"ループバック {len(self.pick_loopback.devices)} デバイス）"
            )
            color = "#080"
        self.label_devices.configure(text=text, foreground=color)
        self.label_devices.grid()
        logger.info("Device rescan: %s", text)

    # ------------------------------------------------- silence measurement
    def _on_toggle_measure(self) -> None:
        if self._measure_monitor is None:
            self._start_measure()
        else:
            self._finish_measure()

    def _start_measure(self) -> None:
        # Reuse AudioLevelMonitor — the exact RMS pipeline the production
        # silence gate compares this threshold against, so there is no
        # calibration mismatch between measurement and runtime.
        from audio_score_follower.core.audio_level import AudioLevelMonitor

        monitor = AudioLevelMonitor(device=self.pick_mic.value())
        monitor.start(timeout_sec=5.0)
        if not monitor.is_available():
            monitor.stop()
            self.label_measure.configure(
                text="マイクを開けませんでした — デバイス選択を確認してください",
                foreground="#c00",
            )
            return
        self._measure_monitor = monitor
        self._measure_samples = []
        self.button_measure.configure(text="測定終了")
        self.label_measure.configure(foreground="#555")
        self.root.after(_MEASURE_POLL_MS, self._poll_measure)

    def _poll_measure(self) -> None:
        if self._measure_monitor is None:
            return  # measurement finished/aborted; drop the pending tick
        db = self._measure_monitor.get_level_db()
        if math.isfinite(db):
            self._measure_samples.append(db)
        self.label_measure.configure(
            text=f"無音状態で測定中… 現在 {db:.1f} dBFS "
                 f"(サンプル {len(self._measure_samples)})"
        )
        self.root.after(_MEASURE_POLL_MS, self._poll_measure)

    def _finish_measure(self) -> None:
        monitor = self._measure_monitor
        self._measure_monitor = None
        monitor.stop()
        self.button_measure.configure(text="無音測定")
        try:
            margin_db = float(self.var_margin.get())
        except ValueError:
            self.label_measure.configure(
                text="測定失敗: 無音測定マージンの数値が不正です",
                foreground="#c00",
            )
            return
        try:
            result = compute_silence_threshold(
                self._measure_samples, margin_db=margin_db
            )
        except ValueError as exc:
            self.label_measure.configure(text=f"測定失敗: {exc}", foreground="#c00")
            return
        self.var_silence.set(f"{result.threshold_db:.1f}")
        self.label_measure.configure(
            text=(
                f"閾値を {result.threshold_db:.1f} dBFS に設定しました "
                f"(中央値 {result.median_db:.1f} / p10 {result.p10_db:.1f} / "
                f"マージン {margin_db:+.1f} / n={result.count})"
            ),
            foreground="#080",
        )
        logger.info(
            "Silence measurement: threshold=%.1f dBFS "
            "(median=%.1f p10=%.1f margin=%.1f n=%d)",
            result.threshold_db, result.median_db, result.p10_db,
            margin_db, result.count,
        )

    def _abort_measure(self) -> None:
        """Stop a running measurement without applying a threshold."""
        if self._measure_monitor is None:
            return
        monitor = self._measure_monitor
        self._measure_monitor = None
        monitor.stop()
        self.button_measure.configure(text="無音測定")
        self.label_measure.configure(text=_MEASURE_IDLE_TEXT, foreground=_HINT_FG)

    # ---------------------------------------------- noise-suppression check
    def _on_check_nc(self) -> None:
        """Probe the currently-selected mic for OS-level noise suppression.

        Always reads from the mic picker regardless of the active input
        source, mirroring the 無音測定 button (Issue #19 lesson: source-
        linked disabling confused operators before). The WinRT call
        blocks the UI briefly (~100-300ms observed); acceptable for a
        one-shot pre-flight check.
        """
        self.button_check_nc.configure(state="disabled")
        self.label_nc.configure(text="確認中…", foreground="#555")
        self.label_nc.grid()
        self.root.update_idletasks()
        try:
            report = probe_capture_effects(self.pick_mic.value())
        finally:
            self.button_check_nc.configure(state="normal")

        headline = report.headline_ja()
        if report.has_noise_suppression or report.suspicious_name:
            color = "#c00"
        elif not report.probe_available or not report.device_matched:
            color = "#c60"
        else:
            color = "#080"
        self.label_nc.configure(text=headline, foreground=color)

        show_settings_button = report.has_noise_suppression
        if show_settings_button and not self._nc_settings_button_visible:
            self.button_open_sound_settings.pack(side="left", padx=(8, 0))
            self._nc_settings_button_visible = True
        elif not show_settings_button and self._nc_settings_button_visible:
            self.button_open_sound_settings.pack_forget()
            self._nc_settings_button_visible = False

    def _on_open_sound_settings(self) -> None:
        try:
            os.startfile(SOUND_SETTINGS_URI)  # noqa: S606 (fixed OS URI, no user input)
        except OSError as exc:
            logger.warning("Failed to open sound settings: %s", exc)
            messagebox.showwarning(
                "起動エラー",
                f"サウンド設定を開けませんでした ({exc})。\n"
                "手動でマイクのプロパティ→「レベル」/「拡張機能」タブを確認してください。",
                parent=self.root,
            )

    # ------------------------------------------------------- movement table
    def _show_movement_rows(self, rows: list[MovementRow]) -> None:
        """(Re)build the per-movement table: 楽章 | スライド | 音源ファイル."""
        for child in self.frm_movements.winfo_children():
            child.destroy()
        self._movement_rows = list(rows)
        self._movement_vars = []
        self._movement_wav_widgets = []
        if not rows:
            self._hint(self.frm_movements, "設定ファイルを選ぶと楽章が並びます").pack(anchor="w")
            return

        if len(rows) <= _MAX_VISIBLE_MOVEMENTS:
            grid = ttk.Frame(self.frm_movements)
            grid.pack(fill="x")
            canvas = None
        else:
            # Fixed-height scrolling table: the window must stay on a
            # 1280x800 screen whatever the movement count.
            canvas = tk.Canvas(
                self.frm_movements, highlightthickness=0, borderwidth=0,
                background=ttk.Style(self.root).lookup("TFrame", "background"),
            )
            bar = ttk.Scrollbar(self.frm_movements, orient="vertical", command=canvas.yview)
            canvas.configure(yscrollcommand=bar.set)
            bar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="x", expand=True)
            grid = ttk.Frame(canvas)
            canvas.create_window(0, 0, window=grid, anchor="nw")
            canvas.bind("<Enter>", lambda _e: canvas.bind_all(
                "<MouseWheel>", lambda e: canvas.yview_scroll(-int(e.delta / 120), "units")))
            canvas.bind("<Leave>", lambda _e: canvas.unbind_all("<MouseWheel>"))
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(2, weight=1)
        # Small font and thin buttons: five rows must fit the 800px budget
        # together with the rest of the form (tests/test_gui_layout.py).
        ttk.Style(self.root).configure("Row.TButton", font=self._font_small, padding=(4, -2))
        small = {"font": self._font_small}

        for col, text in enumerate(("楽章", "スライド: URL か .pptx（空欄 = ドライラン）", "音源ファイル")):
            ttk.Label(grid, text=text, foreground=_HINT_FG, font=self._font_small).grid(
                row=0, column=col, sticky="w", padx=(0, 6))
        for i, row in enumerate(rows, start=1):
            # One line per movement: a long score name is cut, with the
            # full name on hover.
            label = ttk.Label(grid, text=_ellipsize(row.label, 16), **small)
            label.grid(row=i, column=0, sticky="w", padx=(0, 6))
            attach_help(row.label, label)
            url_var = tk.StringVar(value=(row.video if row.is_playback else row.slide_url) or "")
            wav_var = tk.StringVar(value=row.input_wav or "")
            if row.is_playback or not row.is_video:
                # A PowerPoint file, or the video that takes the deck's
                # column, is picked with a 参照… in the same cell (no extra
                # column: the 1280x800 budget).
                browse = self._on_browse_video if row.is_playback else self._on_browse_deck
                cell = ttk.Frame(grid)
                cell.grid(row=i, column=1, sticky="we", padx=(0, 6))
                entry_url = ttk.Entry(cell, textvariable=url_var, width=28, **small)
                entry_url.pack(side="left", fill="x", expand=True)
                ttk.Button(
                    cell, text="参照…", style="Row.TButton",
                    command=lambda v=url_var, b=browse: b(v),
                ).pack(side="left", fill="y", padx=(6, 0))
            else:
                entry_url = ttk.Entry(grid, textvariable=url_var, width=34, **small)
                entry_url.grid(row=i, column=1, sticky="we", padx=(0, 6))
                url_var.set("（動画の楽章）")
                entry_url.configure(state="disabled")
            entry_wav = ttk.Entry(grid, textvariable=wav_var, width=34, **small)
            entry_wav.grid(row=i, column=2, sticky="we")
            button = ttk.Button(
                grid, text="参照…", style="Row.TButton",
                command=lambda v=wav_var: self._on_browse_wav(v),
            )
            button.grid(row=i, column=3, sticky="nswe", padx=(6, 0))
            self._movement_vars.append((url_var, wav_var))
            self._movement_wav_widgets += [entry_wav, button]

        if canvas is not None:
            grid.update_idletasks()
            # Height of the header plus the first _MAX_VISIBLE_MOVEMENTS rows.
            _x, y, _w, h = grid.grid_bbox(0, 0, 3, _MAX_VISIBLE_MOVEMENTS)
            canvas.configure(
                width=grid.winfo_reqwidth(), height=y + h,
                scrollregion=(0, 0, grid.winfo_reqwidth(), grid.winfo_reqheight()),
            )
        self._on_source_changed()

    def _collect_movement_rows(self) -> list[MovementRow]:
        """The table as edited, in config order."""
        return [
            MovementRow(
                label=row.label,
                slide_url=None if row.is_video else (url_var.get().strip() or None),
                input_wav=wav_var.get().strip() or None,
                is_video=row.is_video,
                is_playback=row.is_playback,
                video=(url_var.get().strip() or None) if row.is_playback else None,
            )
            for row, (url_var, wav_var) in zip(self._movement_rows, self._movement_vars)
        ]

    def _on_browse_deck(self, var: tk.StringVar) -> None:
        # Open next to the file already chosen; the field may hold a URL.
        current = var.get().strip()
        initial = Path(current).parent if is_powerpoint_path(current) else Path("data")
        chosen = filedialog.askopenfilename(
            parent=self.root, title="PowerPoint ファイルを選択",
            initialdir=str(initial if initial.exists() else Path(".")),
            filetypes=[("PowerPoint", "*.pptx *.ppsx")],
        )
        if chosen:
            var.set(chosen)

    def _on_browse_video(self, var: tk.StringVar) -> None:
        initial = str(Path("data") / "movie")
        if not Path(initial).exists():
            initial = "."
        chosen = filedialog.askopenfilename(
            parent=self.root, title="動画ファイルを選択", initialdir=initial,
            filetypes=[("動画ファイル", "*.mp4 *.webm"), ("すべて", "*.*")],
        )
        if chosen:
            var.set(chosen)

    def _on_browse_wav(self, var: tk.StringVar) -> None:
        initial = str(Path("data") / "reference_audio")
        if not Path(initial).exists():
            initial = "."
        chosen = filedialog.askopenfilename(
            parent=self.root, title="音源ファイルを選択", initialdir=initial,
            filetypes=[
                ("音声ファイル", "*.wav *.mp3 *.flac *.ogg *.m4a"),
                ("すべて", "*.*"),
            ],
        )
        if chosen:
            var.set(chosen)

    # ------------------------------------------------------------ start/cancel
    def _build_options(self) -> Optional[LaunchOptions]:
        path = self._current_config_path()
        if path is None:
            messagebox.showerror("入力エラー", "設定ファイルを選択してください", parent=self.root)
            return None
        try:
            silence = float(self.var_silence.get())
            cooldown = float(self.var_cooldown.get())
            margin = float(self.var_margin.get())
        except ValueError:
            messagebox.showerror(
                "入力エラー", "詳細設定の数値が不正です", parent=self.root
            )
            return None
        src = self.var_source.get()
        # Slide decks and recordings come from the movement table (saved
        # into movements[] before the app starts), not from these fields.
        return LaunchOptions(
            config_path=path,
            slide_url=None,
            input_source=src,
            input_wav=None,
            play_audio=bool(self.var_play_audio.get()) and src == INPUT_SOURCE_WAV,
            mic_device=self.pick_mic.value(),
            loopback_device=self.pick_loopback.value(),
            verbose=bool(self.var_verbose.get()),
            silence_threshold_db=silence,
            cooldown_seconds=cooldown,
            silence_margin_db=margin,
            viz=bool(self.var_viz.get()),
            status_overlay=bool(self.var_status_overlay.get()),
        )

    def _on_start(self) -> None:
        # Release the measurement mic stream before the app opens its own.
        self._abort_measure()
        opts = self._build_options()
        if opts is None:
            return
        rows = self._collect_movement_rows()
        errors = validate(opts, movement_rows=rows)
        if errors:
            messagebox.showerror("入力エラー", "\n".join(errors), parent=self.root)
            return
        try:
            save_launcher_settings(
                opts.config_path, opts,
                mic_device_name=self.pick_mic.selected_name(),
                loopback_device_name=self.pick_loopback.selected_name(),
                movement_rows=rows,
            )
        except ValueError as exc:
            # The config changed on disk since it was selected: the rows
            # no longer line up with its movements, and the app reads the
            # decks / recordings from there — do not start on stale data.
            messagebox.showerror("保存エラー", str(exc), parent=self.root)
            return
        except OSError as exc:
            messagebox.showwarning(
                "保存エラー",
                f"設定の保存に失敗しました ({exc})。\n起動は続行します。",
                parent=self.root,
            )
        self.result = opts
        self.root.destroy()

    def _on_cancel(self) -> None:
        self._abort_measure()
        self.result = None
        self.root.destroy()

    # ------------------------------------------------------------ offline build
    def _on_open_build(self) -> None:
        """Open the offline-build screen; pre-select a config it generates.

        Lazy import keeps the launcher's cold-start free of the build
        screen's module until the operator actually asks for it.
        """
        self._abort_measure()  # release the measurement mic before navigating
        from audio_score_follower.ui.build_window import run_build_window

        generated = run_build_window(
            self.root, self.config_dir, self._current_config_path()
        )
        if generated is None:
            return
        self._refresh_config_list()
        path_str = str(generated)
        values = list(self.combo_config["values"])
        if path_str not in values:
            values.insert(0, path_str)
            self.combo_config["values"] = values
        self.var_config.set(path_str)
        self._on_config_selected()


def run_launcher(config_dir: Optional[Path] = None) -> Optional[LaunchOptions]:
    """Show the launcher window (blocking). None = cancelled / closed.

    ``config_dir`` defaults to the project's config/ directory resolved
    independently of the CWD (Issue #7); pass an explicit path to
    override (tests do).

    The Tk root is destroyed before returning so the follower app can
    create its own root afterwards.
    """
    if config_dir is None:
        config_dir = default_config_dir()
    root = tk.Tk()
    try:
        window = _LauncherWindow(root, config_dir)
        root.mainloop()
        return window.result
    finally:
        try:
            root.destroy()
        except tk.TclError:
            pass  # already destroyed by 開始/キャンセル
