#!/usr/bin/env python3
"""
core/trigger_engine.py - Slide-trigger firing + manual overrides.

Extracted from ``main.AudioScoreFollowerApp``. Owns the trigger-executor
daemon thread (polls the current measure from AppState and fires slide
presses when a trigger measure is reached), plus the manual →/← override
helpers that fire a slide and re-anchor the follower.

The follower, warp lookup and score mapper are recreated on every
movement load, so this engine reads them through getter callables rather
than capturing (soon-stale) references. A ``notify_seek`` callback lets
the app record the wall-clock time of forward re-anchors so its jump
detector can suppress the expected post-seek jump.

Firing conditions (all AND):
  1. current measure >= a trigger measure (reached or passed; see
     ``_pick_due_trigger`` for why passed triggers still fire)
  2. smoothed confidence >= _TRIGGER_CONFIDENCE_FLOOR
  3. not flagged as mismatched
  4. CooldownTimer.should_trigger() allows it
  5. that measure hasn't fired yet (_fired_trigger_measures)
  6. the operator hasn't ended the performance (state.performance_ended,
     Issue #44 — 「■ 演奏終了」 / E stops the worker + suppresses triggers)
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from audio_score_follower.core.cooldown_timer import CooldownTimer
from audio_score_follower.core.oltw_follower import OnlineDTWFollower
from audio_score_follower.core.score_mapper import ScoreMapper
from audio_score_follower.core.state_manager import AppState
from audio_score_follower.core.warp_lookup import WarpLookup

logger = logging.getLogger(__name__)

# How often the trigger executor checks for measure hits.
_TRIGGER_POLL_HZ = 20
# Minimum smoothed OLTW confidence before triggers are allowed to fire.
# Acts as the "lock-in" condition that InertiaEngine provided in
# live-score-sync; below this, alignment hasn't stabilised yet and
# firing the measure-1 trigger at startup would be spurious.
_TRIGGER_CONFIDENCE_FLOOR = 0.30
# Auto-fire hold after a manual ←. A frame computed before the seek can
# still publish the old measure (one frame, ~0.1 s), which would make the
# trigger just undone look "passed, unfired" and fire it straight back.
_UNDO_HOLD_SEC = 0.5


class TriggerEngine:
    """Trigger-executor thread + manual slide overrides."""

    def __init__(
        self,
        *,
        state: AppState,
        cooldown: CooldownTimer,
        slide_controller,
        stop_event: threading.Event,
        get_oltw: Callable[[], Optional[OnlineDTWFollower]],
        get_warp_lookup: Callable[[], Optional[WarpLookup]],
        get_score_mapper: Callable[[], Optional[ScoreMapper]],
        get_cooldown_seconds: Callable[[], float],
        notify_seek: Callable[[], None],
    ) -> None:
        self.state = state
        self.cooldown = cooldown
        self.slide_controller = slide_controller
        self._stop_event = stop_event
        self._get_oltw = get_oltw
        self._get_warp_lookup = get_warp_lookup
        self._get_score_mapper = get_score_mapper
        self._get_cooldown_seconds = get_cooldown_seconds
        self._notify_seek = notify_seek

        self._fired_trigger_measures: set[int] = set()
        # Makes each "read the state, fire, record" step atomic between the
        # trigger thread, the operator's keys (Tk thread) and movement loads.
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None

    # -------------------------------------------------- lifecycle
    def start(self) -> None:
        """Spawn the trigger-executor daemon thread."""
        self._thread = threading.Thread(
            target=self._run_loop, name="trigger-executor", daemon=True
        )
        self._thread.start()

    def reset_for_movement(self) -> None:
        """Clear the fired-trigger set on movement (re)load.

        Call AFTER ``state.set_movement``: cleared first, the old
        movement's passed triggers look unfired until the state changes.
        """
        with self._lock:
            self._fired_trigger_measures.clear()
            self._publish_last_fired()

    def _publish_last_fired(self) -> None:
        """Tell the console which slide is up. Call after every change to
        the fired set (scenes skipped in ``_pick_due_trigger`` are always
        followed by a higher fire, which publishes)."""
        self.state.set_last_fired(max(self._fired_trigger_measures, default=None))

    # -------------------------------------------------- trigger loop
    def _run_loop(self) -> None:
        logger.info("Trigger loop started (%.0f Hz)", _TRIGGER_POLL_HZ)
        interval = 1.0 / _TRIGGER_POLL_HZ
        while not self._stop_event.is_set():
            try:
                with self._lock:
                    self._poll_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("Trigger loop error: %s", exc, exc_info=True)
            time.sleep(interval)
        logger.info("Trigger loop exiting")

    def _poll_once(self) -> None:
        """Fire the due trigger, if any. Called with ``_lock`` held."""
        snapshot = self.state.get_all()
        triggers = snapshot["triggers"]
        current_measure = snapshot["measure"]

        if not triggers:
            return

        # Operator pressed 「■ 演奏終了」 (Issue #44): the follower
        # worker is stopped, so the measure count is stale. Suppress
        # firing and clear the next-trigger display.
        if snapshot["performance_ended"]:
            self.state.set_next_trigger(None)
            return

        self._update_trigger_markers(triggers, current_measure)

        if not self._count_is_trusted(snapshot) or snapshot["cooldown_active"]:
            return

        trig = self._pick_due_trigger(triggers, current_measure)
        if trig is not None:
            measure = int(trig["measure"])
            self.execute_action(trig.get("action", "right"), source="auto", trigger=trig)
            self.cooldown.mark_triggered(measure)
            self.state.activate_cooldown(self._get_cooldown_seconds())
            self._fired_trigger_measures.add(measure)
            self._publish_last_fired()

    @staticmethod
    def _count_is_trusted(snapshot: Dict) -> bool:
        """Whether the measure count may be acted on.

        False until OLTW has locked in (confidence floor), and while the
        drift detector suspects the count has lost the performance —
        advancing slides on a mistracked position is worse than a late
        slide the operator fixes manually.
        """
        return (
            snapshot["confidence"] >= _TRIGGER_CONFIDENCE_FLOOR
            and not snapshot["is_mismatched"]
        )

    def _pick_due_trigger(
        self, triggers: List[Dict], current_measure: int
    ) -> Optional[Dict]:
        """The trigger to fire now, or None.

        A trigger is due once the count has REACHED OR PASSED its measure,
        not only while the count sits exactly on it. Exact-match firing
        lost any trigger whose measure the count never displayed — e.g.
        the measure-1 trigger when tracking starts inside measure 2 — and
        because a slide deck advances one key press at a time, one lost
        press left every later slide one page behind for the rest of the
        movement.

        Slides: the LOWEST passed, unfired trigger, one per call. Each
        fire starts the cooldown, so a count that jumped over several
        triggers catches up one press per cooldown, and a wrong forward
        jump cannot flip a run of slides at once (mismatch suppression in
        the loop also holds them while the count is suspect).

        Video movements: each trigger plays its OWN scene, so there is
        nothing to catch up — replaying stale scenes would only flash
        them. Fire the HIGHEST passed one and mark the skipped ones as
        fired so they never play late.
        """
        due = [
            t for t in triggers
            if int(t["measure"]) <= current_measure
            and int(t["measure"]) not in self._fired_trigger_measures
            and self.cooldown.should_trigger(int(t["measure"]))
        ]
        if not due:
            return None
        if any("video" in t for t in triggers):
            latest = max(due, key=lambda t: int(t["measure"]))
            for t in due:
                if t is not latest:
                    self._fired_trigger_measures.add(int(t["measure"]))
            return latest
        return min(due, key=lambda t: int(t["measure"]))

    def _update_trigger_markers(
        self, triggers: List[Dict], current_measure: int
    ) -> None:
        """Publish the 前 / 次 trigger measures for the operator console.

        Both markers are derived from the current position; only 「次」
        additionally skips triggers that already fired (so a trigger on
        the measure we are sitting in does not re-advertise itself).
        「前」 deliberately does NOT consult the fired set — after a manual
        ← the count moves back, and a fired-set reading would keep
        pointing at a trigger the music is no longer past. None means
        "nothing passed yet"; AppState renders that as measure 1, where
        every deck starts.
        """
        upcoming = [
            t["measure"] for t in triggers
            if t["measure"] > current_measure
            and t["measure"] not in self._fired_trigger_measures
        ]
        self.state.set_next_trigger(min(upcoming) if upcoming else None)

        passed = [t["measure"] for t in triggers if t["measure"] <= current_measure]
        self.state.set_prev_trigger(max(passed) if passed else None)

    def execute_action(
        self,
        action: str,
        *,
        source: str = "auto",
        trigger: Optional[Dict] = None,
    ) -> None:
        """Send a single slide keypress and log it with provenance.

        Args:
            action: "right" or "left".
            source: "auto" (fired by trigger loop from OLTW position) or
                "manual" (user pressed ← / → / Space). Goes into the
                log line so post-hoc review can tell which advances
                were the human compensating for tracking drift.
            trigger: the trigger dict (with measure, note, and the
                optional author of the note) when known; included in
                the log for context. ``author`` is appended only when
                present, so configs without it keep the old log format.
        """
        video_movement = any("video" in t for t in self.state.current_triggers)
        if video_movement and trigger is None:
            # A bare →/← (no trigger left to consume) has no scene to show,
            # and a key press would land on the hidden deck.
            logger.info("Video movement: %s [%s] has no scene; ignored", action, source)
            return
        try:
            if video_movement:
                self._show_scene(action, trigger)
            else:
                self.slide_controller.press(action)
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "Slide action %s failed [%s]: %s", action, source, exc, exc_info=True
            )
            return
        if source == "manual":
            self.state.mark_manual_adjustment()
        if trigger is not None:
            author = trigger.get("author") or ""
            video = trigger.get("video")
            logger.info(
                "Slide %s [%s] measure=%d note=%s%s%s",
                action, source, trigger.get("measure"),
                trigger.get("note", ""),
                f" author={author}" if author else "",
                f" video={Path(video).name}" if video else "",
            )
        else:
            logger.info("Slide %s [%s]", action, source)

    def _show_scene(self, action: str, trigger: Dict) -> None:
        """Video-movement counterpart of a key press.

        "right" plays the trigger's own scene (not "the next file"), so a
        trigger skipped by a measure jump never shifts later scenes. "left"
        is the manual undo of ``trigger``: show the PREVIOUS scene's last
        frame, still — replaying it would show its comments twice. When
        the undone trigger fires again, its scene plays from the top.
        """
        ordered = sorted(self.state.current_triggers, key=lambda t: t["measure"])
        idx = next(i for i, t in enumerate(ordered) if t["measure"] == trigger["measure"])
        if action == "left":
            prev = ordered[idx - 1]["video"] if idx > 0 else None
            self.slide_controller.hold_video_end(prev)
        else:
            nxt = ordered[idx + 1]["video"] if idx + 1 < len(ordered) else None
            self.slide_controller.play_video(trigger["video"], nxt)

    # ----------------------- manual override helpers -----------------
    def _find_next_pending_trigger(self) -> Optional[Dict]:
        """Lowest-measure trigger that hasn't been fired yet.

        Returns None when every trigger in the current movement has
        already fired.
        """
        triggers = self.state.current_triggers
        pending = [
            t for t in triggers
            if t["measure"] not in self._fired_trigger_measures
        ]
        if not pending:
            return None
        return min(pending, key=lambda t: t["measure"])

    def _find_last_fired_trigger(self) -> Optional[Dict]:
        """Highest-measure trigger that has been fired so far.

        We use "highest measure" rather than "most-recently-fired by
        wall-clock time" because triggers naturally fire in score order
        during live performance; if the user has been pressing manual
        overrides out of order they probably want to undo the latest
        position in the score, not the latest in time.
        """
        if not self._fired_trigger_measures:
            return None
        last_measure = max(self._fired_trigger_measures)
        triggers = self.state.current_triggers
        for t in triggers:
            if t["measure"] == last_measure:
                return t
        return None

    def _reanchor(self, frame: int, *, allow_catchup: bool) -> None:
        """Seek OLTW to ``frame`` and publish that position right away.

        Without the second half the state keeps the pre-seek measure until
        the next frame arrives (never, once the input has stopped), and
        the auto loop fires triggers on a position the operator has just
        corrected.
        """
        oltw = self._get_oltw()
        warp_lookup = self._get_warp_lookup()
        score_mapper = self._get_score_mapper()
        if oltw is None or warp_lookup is None or score_mapper is None:
            return
        oltw.seek(frame, allow_catchup=allow_catchup)
        fr = warp_lookup.feature_config.effective_frame_rate()
        measure, beat_in_measure, beat = warp_lookup.ref_to_measure_and_beat(
            frame / fr, score_mapper
        )
        self.state.update_beat_measure(beat, measure, beat_in_measure + 1.0)

    def advance_to_next_trigger(self) -> None:
        """User pressed →: send slide right, then re-sync OLTW.

        The user is saying "the performance is at or past the next
        trigger measure" — so we (1) send the press, (2) mark that
        trigger as fired so the auto loop doesn't double-fire, and
        (3) seek OLTW to that measure's reference time so future
        auto-triggers fire from the correct downstream context.

        Exception to (3): a trusted count that is already past the
        trigger. The operator is then only catching the SLIDE up, and
        seeking would drag a correct count back — pressing → with the
        measure-1 trigger still unfired reset the count to 1. An
        untrusted count is still re-anchored: → is how the operator
        corrects it (README 「本番中のリカバリ手順」).
        """
        with self._lock:
            snapshot = self.state.get_all()
            current = int(snapshot["measure"])
            trusted = self._count_is_trusted(snapshot)
            nxt = self._find_next_pending_trigger()
            if trusted and nxt is not None and "video" in nxt:
                # Same choice as the auto loop: the latest passed scene,
                # never a stale one.
                nxt = self._pick_due_trigger(snapshot["triggers"], current) or nxt
            warp_lookup = self._get_warp_lookup()
            score_mapper = self._get_score_mapper()
            if nxt is None or warp_lookup is None or score_mapper is None:
                # No trigger to consume — fall back to bare slide press.
                self.execute_action("right", source="manual")
                return

            measure = int(nxt["measure"])
            try:
                ref_t = warp_lookup.measure_to_ref_time(measure, score_mapper)
            except Exception as exc:  # noqa: BLE001
                logger.error("measure_to_ref_time failed for m=%d: %s", measure, exc)
                self.execute_action("right", source="manual")
                return

            self.execute_action(nxt.get("action", "right"), source="manual", trigger=nxt)
            self.cooldown.mark_triggered(measure)
            self.state.activate_cooldown(self._get_cooldown_seconds())
            self._fired_trigger_measures.add(measure)
            self._publish_last_fired()
            if trusted and measure < current:
                logger.info(
                    "Manual sync: slide caught up to measure %d; count stays at %d",
                    measure, current,
                )
                return
            fr = warp_lookup.feature_config.effective_frame_rate()
            self._reanchor(int(round(ref_t * fr)), allow_catchup=True)
            self._notify_seek()
            logger.info(
                "Manual sync: OLTW re-anchored to measure %d (ref_t=%.2fs)",
                measure, ref_t,
            )

    def back_to_prev_trigger(self) -> None:
        """User pressed ←: send slide left, then re-sync OLTW backwards.

        The user is saying "the performance is BEFORE the most-recent
        slide change". We (1) send the left press, (2) un-fire the
        most-recently fired trigger so it can fire again when the
        music re-enters that region, and (3) seek OLTW back to just
        BEFORE that measure so we won't immediately re-trigger it
        on the next live frame.
        """
        with self._lock:
            last = self._find_last_fired_trigger()
            warp_lookup = self._get_warp_lookup()
            score_mapper = self._get_score_mapper()
            if last is None or warp_lookup is None or score_mapper is None:
                self.execute_action("left", source="manual")
                return

            measure = int(last["measure"])
            try:
                ref_t = warp_lookup.measure_to_ref_time(measure, score_mapper)
            except Exception as exc:  # noqa: BLE001
                logger.error("measure_to_ref_time failed for m=%d: %s", measure, exc)
                self.execute_action("left", source="manual")
                return

            self.execute_action("left", source="manual", trigger=last)
            self.cooldown.unmark_triggered(measure)
            self._fired_trigger_measures.discard(measure)
            self._publish_last_fired()
            # Seek to a frame slightly BEFORE the measure's start so the
            # auto loop won't immediately re-fire on the next OLTW tick.
            # No post-seek catchup: the operator says the music is BEFORE
            # this point, so an automatic forward scan would re-defeat
            # the back-step. This backward re-anchor deliberately does NOT
            # notify_seek — the jump detector's grace period is only for
            # forward catchup jumps.
            fr = warp_lookup.feature_config.effective_frame_rate()
            pre_frame = max(0, int(round(ref_t * fr)) - max(1, int(round(0.2 * fr))))
            self._reanchor(pre_frame, allow_catchup=False)
            self.state.activate_cooldown(_UNDO_HOLD_SEC)
            logger.info(
                "Manual sync: OLTW re-anchored before measure %d "
                "(ref_frame=%d, ~%.2fs)",
                measure, pre_frame, pre_frame / fr,
            )
