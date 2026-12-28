#!/usr/bin/env python3
"""
config/loader.py - Configuration File Parser

Loads config.json and provides access to movement definitions, trigger
settings, and global parameters. Forked from live-score-sync; extended
with ``built_dir`` per movement so the OLTW follower knows where to load
the offline-built warping_path + reference_cens artifacts.
"""

import json
import logging
from pathlib import Path
from typing import Optional, List, Dict

logger = logging.getLogger(__name__)

_VALID_ACTIONS = {"right", "left"}
_POWERPOINT_SUFFIXES = (".pptx", ".ppsx")


class ConfigError(ValueError):
    """Raised when config.json has a syntax error or invalid structure."""


# Keys a playback movement must not carry: it is not tracked, so a score,
# build, deck or trigger would be silently ignored — an error says so
# instead of letting the operator believe they take effect. (input_wav is
# allowed: in file-input mode it is played along with the silent video.)
_PLAYBACK_FORBIDDEN = ("triggers", "slide_url", "xml_file", "built_dir")


def is_playback_movement(movement: Dict) -> bool:
    """A movement that only plays one video, untracked (``video`` on the movement)."""
    return "video" in movement


def is_video_movement(movement: Dict) -> bool:
    """A movement shown on the video layer: a playback movement, or one
    whose triggers play scene videos (validated: all or none)."""
    return is_playback_movement(movement) or any(
        "video" in t for t in movement.get("triggers", [])
    )


def is_powerpoint_path(deck: Optional[str]) -> bool:
    """Whether a deck setting names a PowerPoint file, not a URL."""
    return bool(deck) and "://" not in deck and deck.strip().lower().endswith(_POWERPOINT_SUFFIXES)


class ConfigLoader:
    """Parses and manages config.json.

    Schema (audio-score-follower variant)::

        {
          "settings": {
            "cooldown_seconds": 3.0,
            "mic_device": null,
            "loopback_device": null,
            "launcher": {"...": "ランチャー GUI (ui/launcher.py) が保存する起動
                          オプション。ConfigLoader は読まない (launch_options.py
                          が raw JSON として読み書きする)"},
            "oltw_search_width": 240,
            "oltw_step_size": 1
          },
          "movements": [
            {
              "id": 1,
              "xml_file": "beethoven5.xml",
              "built_dir": "../data/built/beethoven5_karajan",
              "slide_url": "https://docs.google.com/presentation/d/<ID>/edit",
              "triggers": [
                {"measure": 1, "action": "right", "note": "開始"},
                {"measure": 45, "action": "right", "note": "テーマA",
                 "author": "平（指揮）"}
              ]
            },
            {
              "id": 3,
              "built_dir": "../data/built/fantastique3",
              "triggers": [
                {"measure": 1, "video": "scenes/01_millet.mp4", "note": "ミレー"}
              ]
            },
            {
              "id": 3,
              "video": "../data/movie/fantastique3.mp4"
            }
          ]
        }

    ``video`` makes the trigger play that scene video (path relative to
    this file, resolved to an absolute path here) instead of pressing a
    key on the deck. A movement is all-video or all-slides; the audience
    screen switches between the two when the movement loads.

    ``video`` on the movement itself makes a playback movement: no
    tracking at all (no score, build or triggers), just that one video
    fullscreen — its first frame on load, played on the start press, left
    on its last frame. Its optional ``input_wav`` is played along with the
    (silent) video in file-input mode with play-audio on.

    ``slide_url`` (optional, slides movements only) gives the movement its
    own deck — a Google Slides URL or a .pptx file (path relative to this
    file, resolved here); without it the movement uses the ``--slide-url`` deck. Every
    deck is preloaded at startup, so moving to the next movement (N) swaps
    decks instantly — the gap between movements is short.

    ``input_wav`` (optional, path relative to this file) is the recording
    that movement plays in file-input mode; a CLI ``--input-wav`` overrides
    it for every movement. The launcher edits both per movement.

    ``note`` (解説文) and ``author`` (解説を書いた人) are both optional
    free text on a trigger: neither is validated, and neither affects
    slide control — they exist so the operator can tell from the console
    and the log which annotation is up and who wrote it. ``title_note``
    (optional, on the movement) is the same for the deck's first slide,
    which no trigger describes.
    """

    def __init__(self, config_path: str):
        path = Path(config_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"Config file not found: {config_path}")

        self.config_dir: Path = path.parent

        try:
            with open(path, "r", encoding="utf-8") as f:
                self.config = json.load(f)
        except json.JSONDecodeError as exc:
            raise ConfigError(
                f"config.json の JSON 構文エラー: {exc.msg} "
                f"(行 {exc.lineno}, 列 {exc.colno})\n"
                f"  ヒント: カンマ忘れ・括弧の対応ミスが多い原因です"
            ) from exc

        self.settings = self.config.get("settings", {})
        self.movements = self.config.get("movements", [])
        self.current_movement_idx = 0

        self._validate()

        logger.info(
            "Config loaded: %d movements, cooldown=%.1fs",
            len(self.movements),
            self.get_cooldown_seconds(),
        )

    def resolve_path(self, relative_or_absolute: str) -> str:
        """Resolve a path that may be relative to the config file's directory."""
        p = Path(relative_or_absolute)
        if p.is_absolute():
            return str(p)
        resolved = (self.config_dir / p).resolve()
        return str(resolved)

    def _auto_discover_mxl(self) -> Optional[Path]:
        mxl_files = sorted(self.config_dir.glob("*.mxl"))
        return mxl_files[0] if mxl_files else None

    def _validate(self) -> None:
        if not isinstance(self.movements, list) or not self.movements:
            raise ConfigError(
                "'movements' が空または存在しません。"
                "少なくとも1楽章（movement）を定義してください"
            )

        for mv_idx, movement in enumerate(self.movements):
            mv = f"movements[{mv_idx}]"

            # Existence is checked only when launching in file-input mode
            # (launch_options.validate): mic mode never opens the file.
            # A playback movement may have one too: played with its video.
            if "input_wav" in movement:
                if not isinstance(movement["input_wav"], str) or not movement["input_wav"].strip():
                    raise ConfigError(f"{mv}.input_wav: 音源ファイルのパス（文字列）が必要です")
                movement["input_wav"] = self.resolve_path(movement["input_wav"])

            if not isinstance(movement.get("title_note", ""), str):
                raise ConfigError(f"{mv}.title_note: 1 枚目の文言（文字列）が必要です")

            if is_playback_movement(movement):
                self._validate_playback(movement, mv)
                continue

            if not movement.get("xml_file"):
                discovered = self._auto_discover_mxl()
                if discovered is None:
                    raise ConfigError(
                        f"{mv}: 'xml_file' が指定されておらず、"
                        f"{self.config_dir} に .mxl ファイルも見つかりません"
                    )
                movement["xml_file"] = discovered.name
                logger.info("%s: xml_file 未指定 → '%s' を自動検出", mv, discovered.name)

            if not movement.get("built_dir"):
                raise ConfigError(
                    f"{mv}: 'built_dir' フィールドがありません。"
                    f"asf-build で生成した出力ディレクトリ (warping_path.npz と "
                    f"reference_cens.npy を含むもの) を指定してください"
                )

            triggers = movement.get("triggers", [])
            if not isinstance(triggers, list):
                raise ConfigError(f"{mv}.triggers: リスト形式が必要です")

            # A movement drives either the Slides deck or the video layer,
            # never both: the audience screen shows one of them at a time.
            with_video = sum(1 for t in triggers if "video" in t)
            if 0 < with_video < len(triggers):
                raise ConfigError(
                    f"{mv}.triggers: 'video' 付きと無しのトリガーが混在しています。"
                    f"1 楽章はスライドか動画のどちらか一方にしてください"
                )

            # Whether the URL is really a Slides deck is checked when the
            # app resolves its decks (audience_panel.resolve_decks), which
            # reports it as a ConfigError before the browser opens.

            if "slide_url" in movement:
                if not isinstance(movement["slide_url"], str) or not movement["slide_url"].strip():
                    raise ConfigError(
                        f"{mv}.slide_url: Google スライドの URL か .pptx のパス（文字列）が必要です"
                    )
                if with_video:
                    raise ConfigError(
                        f"{mv}.slide_url: 動画の楽章には指定できません"
                        f"（動画の楽章はスライドを表示しない）"
                    )
                if is_powerpoint_path(movement["slide_url"]):
                    movement["slide_url"] = self.resolve_path(movement["slide_url"].strip())

            for t_idx, trig in enumerate(triggers):
                tp = f"{mv}.triggers[{t_idx}]"

                if "measure" not in trig:
                    raise ConfigError(f"{tp}: 'measure' フィールドがありません")
                try:
                    m = int(trig["measure"])
                    if m < 1:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ConfigError(
                        f"{tp}.measure: 1 以上の整数が必要です "
                        f"(got {trig['measure']!r})"
                    )

                if "video" in trig:
                    if "action" in trig:
                        raise ConfigError(
                            f"{tp}: 'video' と 'action' は同時に指定できません"
                        )
                    video = Path(self.resolve_path(str(trig["video"])))
                    if not video.is_file():
                        raise ConfigError(f"{tp}.video: ファイルが見つかりません: {video}")
                    trig["video"] = str(video)
                    continue

                action = trig.get("action", "right")
                if action not in _VALID_ACTIONS:
                    raise ConfigError(
                        f"{tp}.action: 'right' または 'left' が必要です "
                        f"(got {action!r})"
                    )
                trig["action"] = action

        logger.debug("Config validation passed (%d movements)", len(self.movements))

    def _validate_playback(self, movement: Dict, mv: str) -> None:
        """A playback movement: its video (plus id / note / input_wav) only."""
        extra = [k for k in _PLAYBACK_FORBIDDEN if k in movement]
        if extra:
            raise ConfigError(
                f"{mv}: 動画再生の楽章（'video' 指定）は追随しないため "
                f"{', '.join(repr(k) for k in extra)} は指定できません"
            )
        raw = movement["video"]
        if not isinstance(raw, str) or not raw.strip():
            raise ConfigError(f"{mv}.video: 動画ファイルのパス（文字列）が必要です")
        video = Path(self.resolve_path(raw))
        if not video.is_file():
            raise ConfigError(f"{mv}.video: ファイルが見つかりません: {video}")
        movement["video"] = str(video)

    def has_video_movements(self) -> bool:
        """True when any movement plays scene videos instead of the deck."""
        return any(is_video_movement(m) for m in self.movements)

    def get_current_movement(self) -> Optional[Dict]:
        if self.current_movement_idx < len(self.movements):
            return self.movements[self.current_movement_idx]
        return None

    def next_movement(self) -> bool:
        if self.current_movement_idx < len(self.movements) - 1:
            self.current_movement_idx += 1
            return True
        logger.warning("Already at last movement")
        return False

    def prev_movement(self) -> bool:
        if self.current_movement_idx > 0:
            self.current_movement_idx -= 1
            return True
        logger.warning("Already at first movement")
        return False

    def get_cooldown_seconds(self) -> float:
        return self.settings.get("cooldown_seconds", 3.0)

    # NOTE: there is intentionally no get_silence_threshold_db(). The gate
    # threshold is mic/venue-dependent and no longer stored in config — the
    # launcher measures it per session and passes it to the app in memory
    # (see main.AudioScoreFollowerApp / launch_options.DEFAULT_SILENCE_THRESHOLD_DB).

    def get_gate_activation_sec(self) -> float:
        """Sustained sound required before the silence gate OPENS.

        A momentary noise (cough, dropped program, door) exceeds the
        level threshold for only a fraction of a second; without this
        hold the gate opens instantly and the OLTW advances on the
        noise — irreversibly, because the DP position is monotonic.
        Music onsets sustain, so requiring ~0.7s of continuous sound
        filters transients at the cost of a small unfreeze delay (the
        DP catches up: the position anchor is behind the music, and
        forward search closes sub-second gaps within a few frames).
        """
        return self.settings.get("gate_activation_sec", 0.7)

    def get_start_search_seconds(self) -> float:
        """Initial-search window (seconds) after the manual start button.

        Mic mode starts tracking only when the operator presses
        「▶ 演奏開始」. A human press can lag the actual music onset by
        a few seconds, so the OLTW's first-frame search window is
        widened to this many seconds of the reference (overriding
        ``init_search_width`` when larger) so a late press still lands
        on the true position. Early presses cost nothing: the silence
        gate keeps the follower frozen until sustained sound.
        """
        return self.settings.get("start_search_seconds", 10.0)

    def get_start_gate_timeout_sec(self) -> float:
        """Deadline (seconds) for the silence gate to open after the
        operator's start press before tracking starts anyway (見切り).

        Issue #41: a quiet opening can sit below the gate threshold
        forever, so 「▶ 演奏開始」 alone never started tracking. The
        operator's press is a strong statement that the music is
        starting; if the gate has not seen sustained sound within this
        many seconds of the press, the performance is confirmed and the
        follower unfreezes anyway (lock-in still latches only once real
        music is confidently tracked). Trade-off: pressing early now
        lets the DP run on ambient noise once the timeout fires — press
        at (or just after) the downbeat. 0 disables the timeout (legacy:
        wait for sustained sound indefinitely).
        """
        raw = self.settings.get("start_gate_timeout_sec", 3.0)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            logger.warning(
                "settings.start_gate_timeout_sec must be a number; "
                "got %r — using default 3.0", raw,
            )
            return 3.0
        return max(0.0, value)

    def get_gate_release_sec(self) -> float:
        """Sustained silence required before the silence gate CLOSES.

        Prevents brief inter-note dips from toggling freeze/unfreeze.
        Kept short so real silence still freezes promptly.
        """
        return self.settings.get("gate_release_sec", 0.3)

    def get_mic_device(self):
        if "mic_device" in self.settings:
            return self.settings["mic_device"]
        # In live-score-sync the WSL2 default was "pulse"; on Windows hosts
        # we usually want None (= OS default) instead.
        import sys
        if sys.platform.startswith("linux"):
            return "pulse"
        return None

    def get_loopback_device(self):
        """Output device to capture in loopback mode.

        Returns the value of ``settings.loopback_device`` when present.
        None means "use the system default output device", which is
        resolved at stream-open time by FollowerWorker.
        """
        return self.settings.get("loopback_device", None)

    def get_feature_fusion(self) -> tuple:
        """Return (chroma_weight, onset_weight) for distance fusion.

        Config key ``feature_fusion`` with sub-keys ``chroma_weight``
        and ``onset_weight``. Defaults: 0.7 / 0.3.

        Both weights must be >= 0 and their sum must be > 0. Invalid
        values fall back to the defaults with a WARNING.

        The weights are passed as-is to ``OnlineDTWFollower`` — the
        sum is not enforced to equal 1 so users can experiment with
        absolute scaling. When onset is unavailable (no
        reference_onset.npy) the OLTW ignores onset_weight internally.
        """
        raw = self.settings.get("feature_fusion", {})
        if not isinstance(raw, dict):
            logger.warning(
                "settings.feature_fusion must be a dict; got %r — using defaults",
                raw,
            )
            raw = {}
        _DEFAULT_CHROMA = 0.7
        _DEFAULT_ONSET = 0.3
        try:
            cw = float(raw.get("chroma_weight", _DEFAULT_CHROMA))
            ow = float(raw.get("onset_weight", _DEFAULT_ONSET))
        except (TypeError, ValueError) as exc:
            logger.warning(
                "Invalid feature_fusion weights (%s); using defaults %.1f/%.1f",
                exc, _DEFAULT_CHROMA, _DEFAULT_ONSET,
            )
            return _DEFAULT_CHROMA, _DEFAULT_ONSET
        if cw < 0 or ow < 0 or (cw + ow) <= 0:
            logger.warning(
                "feature_fusion weights must be >= 0 with sum > 0 "
                "(got chroma=%.3f onset=%.3f); using defaults",
                cw, ow,
            )
            return _DEFAULT_CHROMA, _DEFAULT_ONSET
        return cw, ow

    def get_oltw_kwargs(self) -> dict:
        """Return kwargs forwarded to OnlineDTWFollower.

        Keys:
            search_width: forward extent of the search band on the
                reference axis (frames). Wider = more tolerant to tempo
                deviation but more drift-prone. Default 240 ≈ 22s at
                hop=2048/sr=22050 — enough to absorb the 5–10% tempo
                differences typical between recordings of the same work.
            back_inhibit_frames: backward extent of the search band.
                Asymmetric with ``search_width``: forward is wide for
                tempo flexibility, back is narrow so the DP can't latch
                onto an earlier repetition of the same theme. Default
                30 ≈ 2.8s.
            step_size: max reference frames advanced per live frame.
                Default 1 (no skipping).
            step_penalty: extra cost on horizontal/vertical DP transitions
                to bias the alignment toward "1 ref ↔ 1 live" diagonal
                motion. Default 0.06 — picked from a sweep over six
                recordings of the same work: lifts same-recording
                confidence from 0.58 to 0.97 (near-perfect) and cuts
                early stuck plateaus on different recordings from 4-7s
                down to <2s in most cases, with no coverage regressions.
                Going to 0.10 yields marginal further gains but risks
                "race ahead" behaviour on tempo holds.
        """
        defaults = {
            "search_width": 240,
            "back_inhibit_frames": 30,
            "init_search_width": 30,
            "step_size": 1,
            "step_penalty": 0.06,
            # Hard cap on per-live-frame ref advance: prevents the DP's
            # vert chain from racing 10+ measures forward across a
            # similar passage (e.g. theme recapitulation). 50 frames ≈
            # 4.6s ≈ 2-3 measures of marche material — wide enough that
            # the system can still catch up after a brief misalignment,
            # narrow enough that a "sudden 20-measure leap" is
            # structurally impossible. Tested to give 100% coverage on
            # Karajan and 96.5–100% on 5 alternate recordings.
            "max_advance_per_frame": 50,
            # stuck_dp_reset wipes accumulated backward cost when the
            # DP has been trying to step backward for an extended
            # period without making real forward progress — the
            # "cumulative cost lock-in" failure mode that mic input
            # often triggers. Default 12s (loose enough that natural
            # band-DP recovery isn't preempted; tight enough that
            # user-perceptible "the slide is frozen" stalls get an
            # escape after ~12s). Set 0 to disable.
            "stuck_dp_reset_seconds": 12.0,
            # stuck_rematch_seconds is 0 (disabled) by default. The
            # mechanism reliably recovers from "script started after
            # music began" mislocks in headless file-input testing,
            # but produces false forward jumps on mic captures whose
            # chroma is too ambiguous for a global-min position to be
            # trusted. Live mic users should leave this off; file-input
            # workflows that need lead-time recovery can opt in with
            # e.g. {"oltw_kwargs": {"stuck_rematch_seconds": 4.0}} in
            # config.json.
            "stuck_rematch_seconds": 0.0,
            "stuck_rematch_min_advance": 3,
            "stuck_rematch_cost_margin": 0.08,
            "stuck_rematch_min_jump_frames": 60,
            "stuck_rematch_max_jump_frames": 480,
            "stuck_rematch_min_discriminability_ratio": 0.75,
            # Lock-in latch: confidence>=lock_in_confidence sustained
            # for lock_in_frames consecutive frames after the init
            # window establishes that "the piece has been caught".
            # After lock-in, silence-gate freezes switch from
            # position-fixed to inertia progression. Defaults pick
            # ~3 seconds of confident tracking (30 frames at 10.77 Hz).
            "lock_in_frames": 30,
            "lock_in_confidence": 0.45,
            # Inertia mode: entered ONLY via silence-gate freeze()
            # (post-lock-in). Low DP confidence alone does NOT enter
            # inertia — orchestral pp passages can produce low conf
            # while DP is still finding the right position, and
            # overriding with inertia would degrade alt-recording
            # coverage. Exited via _maybe_resync_from_dp when DP
            # confidence recovers within inertia_resync_max_gap_frames.
            "inertia_exit_frames": 3,
            # Position-history window for inertia-rate estimation.
            # 40 frames ≈ 3.7s — long enough to smooth out beat-to-beat
            # jitter, short enough to react to gradual tempo changes.
            "inertia_history_frames": 40,
            # Hard cap on how long inertia may progress before falling
            # back to position-fixed mode. Past this horizon the
            # accumulated rate-estimate error can't be trusted; the
            # operator must manually resync via → or L. Set 0.0 to
            # disable inertia entirely (legacy "freeze locks position").
            # NOTE: the app never calls freeze() after lock-in (the gate
            # only governs until the performance is confirmed, Issue #13),
            # so raising this does not help long rests in production —
            # see docs/oltw.md「現状のアプリでは慣性に入らない」.
            "max_inertia_seconds": 10.0,
            # Maximum gap (ref frames) between DP estimate and inertia
            # position for _maybe_resync_from_dp to accept the DP and
            # exit inertia. None → use search_width (≈22s).
            "inertia_resync_max_gap_frames": None,
            # Display slew: rate-limit on how fast the DISPLAYED position
            # may chase the DP anchor during normal tracking (frames per
            # live frame = max(display_min_advance, rate * factor)).
            # Turns post-stall DP catch-ups (up to max_advance_per_frame
            # = 4.6s in one 93ms frame) into a short steady fast-forward
            # instead of a teleport. Intentional jumps (seek / reset /
            # rematch / inertia resync) still snap instantly. Set
            # display_slew_factor to 0 to disable (raw DP output).
            "display_slew_factor": 3.0,
            "display_min_advance": 2.0,
            # Adaptive low-confidence advance cap: after
            # low_conf_advance_frames consecutive low-conf frames, tighten
            # max_advance_per_frame to
            # max(low_conf_advance_min, ceil(rate * low_conf_advance_factor)).
            # SHIPS DISABLED (0): enable only after eval shows a win on
            # all alternate recordings with no same-recording regression.
            "low_conf_advance_frames": 0,
            "low_conf_advance_factor": 4.0,
            "low_conf_advance_min": 4,
            # Mismatch (drift) detector + bounded forward recovery.
            # Calibrated on 幻想4 (2026-07): a matched alt-performance
            # never sustains smoothed cost > 0.18 longer than 5.4s (48%
            # margin under the 8s gate → zero false positives measured),
            # while wrong-piece / offset-start states sustain 13-30s runs.
            # mismatch_cost_threshold 0 disables the detector entirely.
            "mismatch_cost_threshold": 0.18,
            "mismatch_seconds": 8.0,
            "mismatch_clear_margin": 0.03,
            "mismatch_probe_interval_seconds": 1.0,
            "mismatch_recovery_cost_ceiling": 0.08,
            # 10s search window: the operator corrects coarse drift
            # manually before it grows large, so auto-recovery only needs
            # to close the residual gap after a trigger-granularity manual
            # correction, or catch a gradual drift early. Smaller window =
            # less self-similar exposure.
            "mismatch_recovery_max_jump_seconds": 10.0,
        }
        user_kwargs = self.settings.get("oltw_kwargs", {})
        if not isinstance(user_kwargs, dict):
            logger.warning(
                "settings.oltw_kwargs must be a dict; got %r — ignoring", user_kwargs
            )
            user_kwargs = {}
        return {**defaults, **user_kwargs}

    @classmethod
    def default_oltw_kwargs(cls) -> dict:
        """OLTW defaults without loading a config file.

        Used by headless eval tooling (tasks/eval_tracking.py) so
        parameter sweeps start from the exact same defaults production
        uses, without requiring a config.json.
        """
        dummy = cls.__new__(cls)
        dummy.settings = {}
        return dummy.get_oltw_kwargs()

    def total_movements(self) -> int:
        return len(self.movements)

    def current_movement_number(self) -> int:
        return self.current_movement_idx + 1

    def __repr__(self) -> str:
        return (
            f"ConfigLoader(movements={len(self.movements)}, "
            f"current={self.current_movement_number()}/{self.total_movements()})"
        )
