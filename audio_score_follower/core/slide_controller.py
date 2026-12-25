#!/usr/bin/env python3
"""
slide_controller.py - Audience screen (slides + tracking panel) via Playwright

Owns a Chromium window showing the audience screen (Issue #8): the local
page ``ui/audience/host.html`` with the deck in an ``/embed`` iframe on the
left and the tracking panel on the right. Commands (key presses, panel
updates, back-to-slide-1) are received from other threads via a Queue and
applied from the dedicated worker thread (sync Playwright is
single-threaded by design).

Typical lifecycle::

    sc = SlideController(slide_urls=[deck1_embed, deck2_embed])
    sc.start()
    sc.wait_ready(timeout=30.0)
    sc.press("right")           # advance one slide
    sc.update_panel(view.to_js())
    sc.show_deck(1)             # next movement's deck
    sc.reset_to_first()         # back to slide 1 of the shown deck
    sc.stop()

A deck may also be a PowerPoint file (``.pptx`` path). PowerPoint then
shows it itself and this window becomes a see-through layer on top that
only carries the panel; see ``core/powerpoint_show.py``. Such a deck
needs no key replay when the window is reopened: its show keeps running.

Any URL of a deck works; it is rewritten to ``/embed`` because
``/present`` refuses to be framed. A config may give each movement its
own deck (``audience_panel.resolve_decks``). Every deck is loaded at
startup and kept in the page, so ``show_deck`` only swaps which one is
visible: the gap between movements is too short to wait for a load. On startup the window moves to the
external monitor and goes fullscreen there, leaving the laptop screen to
the operator console. With no external monitor it goes fullscreen on the
only screen, and ``take_console_covered`` tells the console to come back
to the front.

Video movements (config triggers with ``video``) use the same window:
``set_mode("video")`` covers the screen with a fullscreen video layer
(the deck underneath is only hidden, keeping its page), ``play_video``
plays a scene from the top and leaves it on its last frame. Scene videos
are muted, and each is probed at startup so a file this browser cannot
decode is reported before the concert, not at its trigger. A playback
movement (one untracked video) uses the same layer: ``hold_video_start``
shows its first frame until the start press, ``play_video`` plays it and
``pause_video`` stops it where it is.

Recovery when the window is closed (Issue #64)
-----------------------------------------------
Nothing stops the audience window being closed (× / Alt+F4 on the
projector PC; Chromium's beforeunload prompt needs a prior user gesture
and Playwright auto-dismisses dialogs, so it cannot be relied on). The
worker therefore watches for a closed page or a dead browser and opens
the screen again, then restores what the audience saw: the shown deck,
each deck's position, the slides/video mode, the video frame on screen (a
video still playing resumes where it would be by now) and the tracking
panel. A deck's position is restored by re-sending every key
pressed on it since its last reset rather than jumping to a slide number:
the embed viewer counts build steps (animations) as presses too, so only
the same key sequence lands on the same build state.

Action mapping
--------------
The existing config.json uses short action names ("right", "left", ...).
These are mapped to Playwright key identifiers (ArrowRight, ArrowLeft, ...).
Unknown actions are passed through verbatim so any Playwright-valid key name
also works (e.g. "Space", "Enter", "F5").
"""

from __future__ import annotations

import logging
import queue
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Optional, Sequence
from urllib.parse import urlencode

from audio_score_follower.config.loader import is_powerpoint_path
from audio_score_follower.core.powerpoint_show import PowerPointShows, SeeThroughWindow
from audio_score_follower.ui.audience_panel import (
    HOST_HTML,
    pick_presentation_screen,
    to_embed_url,
)

logger = logging.getLogger(__name__)


# Wait before retrying a failed reopen of the audience window.
_REOPEN_RETRY_SEC = 2.0
# Gap between replayed key presses when restoring a deck's position: a
# press sent while the viewer still animates the previous one can be lost.
_REPLAY_GAP_MS = 150

# config.json `action` strings → Playwright key identifiers.
# https://playwright.dev/python/docs/api/class-keyboard#keyboard-press
_KEY_MAP = {
    "right": "ArrowRight",
    "left": "ArrowLeft",
    "up": "ArrowUp",
    "down": "ArrowDown",
    "space": "Space",
    "enter": "Enter",
    "esc": "Escape",
    "escape": "Escape",
    "pgdn": "PageDown",
    "pagedown": "PageDown",
    "pgup": "PageUp",
    "pageup": "PageUp",
}


class SlideController:
    """
    Thread-backed Playwright wrapper for slide control.

    Browser lifetime is bound to the worker thread. Commands are FIFO via a
    queue; key presses are non-blocking from the caller's perspective.
    """

    def __init__(
        self,
        slide_urls: Sequence[str] = (),
        *,
        videos: Sequence[str] = (),
        headless: bool = False,
        viewport: Optional[dict] = None,
        status_overlay: bool = True,
        on_reopened: Optional[Callable[[], None]] = None,
    ) -> None:
        """
        Args:
            slide_urls: Google Slides URLs or .pptx paths of every deck, in the order
                ``show_deck`` indexes them (the first is shown at
                startup). Empty when the config only has video movements.
            videos: Every scene video the config references. They are
                probed once at startup so an undecodable file shows up in
                rehearsal, not at its trigger in the concert.
            headless: Run Chromium without a UI window. Default False; set
                True only for automated tests.
            viewport: Optional viewport dict (``{"width": ..., "height": ...}``).
                Default uses the OS window size.
            status_overlay: Overlay Berlioz and the tracking status in
                the bottom-right corner. False = the slides alone.
            on_reopened: Called (from the worker thread) after a closed
                audience window was opened again, so the operator console
                can say so.
        """
        self.slide_urls = list(slide_urls)
        self.videos = list(videos)
        self.headless = headless
        self.viewport = viewport
        self.status_overlay = status_overlay
        # Startup probe failures, one human-readable line per bad file.
        self.video_problems: list[str] = []
        # PowerPoint decks: index in slide_urls → index in self._ppt.
        self._ppt_index = {
            deck: n for n, deck in enumerate(
                i for i, u in enumerate(self.slide_urls) if is_powerpoint_path(u))
        }
        self._ppt: Optional[PowerPointShows] = None
        # Only one screen: the audience window covers the operator console.
        self._shares_console_screen = False
        self._console_covered = threading.Event()
        self._window: Optional[SeeThroughWindow] = None
        # Decks PowerPoint could not open, one human-readable line each.
        self.deck_problems: list[str] = []
        # Startup probe durations (seconds) of the videos that decode.
        self.video_durations: dict[str, float] = {}
        # Which layer the audience sees; only touched by the worker thread
        # (commands apply in queue order, so reset follows the last mode).
        self._mode = "slides"
        self.on_reopened = on_reopened
        # What the audience should be seeing, recorded as each command is
        # applied, so a reopened window can be put back (see module doc).
        # Worker-thread only, like _mode.
        self._deck = 0
        # Keys sent to each deck since its last reset (its position).
        self._presses: dict[int, list[str]] = {}
        # What the video layer shows: ("black",), ("end", path) = last
        # frame, ("at", path, sec) = a still frame, or ("play", path, t0)
        # = playing since monotonic t0 (as if started from the top).
        self._shown: tuple = ("black",)
        self._last_view: Optional[dict] = None

        self._command_queue: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._fatal_error: Optional[BaseException] = None
        # Latest panel view not yet drawn. Only the newest matters, so
        # update_panel() overwrites it instead of queueing every tick.
        self._view_lock = threading.Lock()
        self._pending_view: Optional[dict] = None

    # ------------------------------------------------------------------ public
    def start(self) -> None:
        """Spawn the Playwright worker thread."""
        if self._thread is not None and self._thread.is_alive():
            logger.warning("SlideController.start() called but thread already running")
            return

        self._stop_event.clear()
        self._ready_event.clear()
        self._fatal_error = None

        self._thread = threading.Thread(
            target=self._run,
            name="slide-controller",
            daemon=True,
        )
        self._thread.start()
        logger.info("SlideController worker thread started")

    def wait_ready(self, timeout: float = 30.0) -> bool:
        """Block until Chromium has loaded the slide URL (or has failed)."""
        return self._ready_event.wait(timeout)

    @property
    def last_error(self) -> Optional[BaseException]:
        """Fatal error from the worker, if any."""
        return self._fatal_error

    def take_console_covered(self) -> bool:
        """True once each time the audience screen was opened on top of the
        operator console (single screen); the console then raises itself."""
        covered = self._console_covered.is_set()
        self._console_covered.clear()
        return covered

    def press(self, action: str) -> None:
        """Queue a key press. Returns immediately; press happens in worker thread."""
        key = _KEY_MAP.get(action.lower(), action)
        self._command_queue.put(("press", key))
        logger.debug("Queued key press: %s → %s", action, key)

    def update_panel(self, view: dict) -> None:
        """Queue a tracking-panel redraw (``PanelView.to_js()``). Non-blocking."""
        with self._view_lock:
            already_queued = self._pending_view is not None
            self._pending_view = view
        if not already_queued:
            self._command_queue.put(("panel", None))

    def show_deck(self, index: int) -> None:
        """Queue showing deck ``index`` of ``slide_urls`` (preloaded: instant).

        The deck shows the page it was left at; a deck not shown before is
        still on slide 1.
        """
        self._command_queue.put(("deck", index))

    def reset_to_first(self) -> None:
        """Queue a return to the start: slide 1 of the shown deck, or black in video mode."""
        self._command_queue.put(("reset", None))

    def set_mode(self, mode: str) -> None:
        """Queue a switch of the audience screen: ``"slides"`` or ``"video"``.

        Entering video mode starts from black. The deck is only hidden,
        so returning to slides resumes on the page it was left at.
        """
        if mode not in ("slides", "video"):
            raise ValueError(f"unknown audience mode: {mode!r}")
        self._command_queue.put(("mode", mode))

    def play_video(self, path: str, next_path: Optional[str] = None) -> None:
        """Queue playing a video from the top (fullscreen, muted).

        ``next_path`` is preloaded afterwards so the following scene
        starts without a decode gap. A video left to its end stays on its
        last frame.
        """
        self._command_queue.put(("play", (path, next_path)))

    def hold_video_end(self, path: Optional[str]) -> None:
        """Queue showing a scene's last frame, still. None shows black."""
        self._command_queue.put(("hold", path))

    def hold_video_start(self, path: str) -> None:
        """Queue showing a video's first frame, still (playback movement
        waiting for its start press)."""
        self._command_queue.put(("hold_start", path))

    def pause_video(self) -> None:
        """Queue stopping the shown video where it is."""
        self._command_queue.put(("pause", None))

    def stop(self, timeout: float = 5.0) -> None:
        """Signal worker to close the browser and exit."""
        self._stop_event.set()
        # Wake the queue.get() if it's blocked
        self._command_queue.put(None)

        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)
            if self._thread.is_alive():
                logger.warning(
                    "SlideController worker did not stop within %.1fs", timeout
                )
        self._thread = None
        logger.info("SlideController stopped")

    # ----------------------------------------------------------------- private
    def _run(self) -> None:
        """Worker thread main loop: own Playwright + process commands."""
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except ImportError as exc:
            self._fatal_error = exc
            logger.error(
                "Playwright is not installed. In the project venv, run:\n"
                "    pip install playwright\n"
                "    playwright install chromium"
            )
            self._ready_event.set()
            return

        try:
            self._start_powerpoint()
            with sync_playwright() as p:
                context, page = self._open_screen(p)
                self._probe_videos(page)

                self._ready_event.set()
                logger.info("SlideController ready.")

                next_reopen_try = 0.0
                while not self._stop_event.is_set():
                    if not _screen_alive(page):
                        # Queued commands wait until the screen is back and
                        # apply after the restore, in order.
                        now = time.monotonic()
                        if now < next_reopen_try:
                            self._stop_event.wait(0.2)
                            continue
                        try:
                            context, page = self._reopen(p, context)
                        except Exception as exc:  # noqa: BLE001
                            logger.error("スライド画面を開き直せませんでした: %s", exc, exc_info=True)
                            next_reopen_try = now + _REOPEN_RETRY_SEC
                        continue

                    self._tend_powerpoint()
                    try:
                        cmd = self._command_queue.get(timeout=0.2)
                    except queue.Empty:
                        continue

                    if cmd is None:
                        # Sentinel from stop()
                        break

                    op, arg = cmd
                    try:
                        self._apply(page, op, arg)
                    except Exception as exc:  # noqa: BLE001
                        logger.error("Slide command %s %s failed: %s", op, arg, exc, exc_info=True)

                try:
                    context.close()  # quits this Chromium too
                except Exception as exc:  # noqa: BLE001
                    logger.debug("Browser teardown raised: %s", exc)

        except Exception as exc:  # noqa: BLE001
            self._fatal_error = exc
            logger.error("SlideController fatal: %s", exc, exc_info=True)
        finally:
            if self._ppt is not None:
                self._ppt.close()
            self._ready_event.set()  # unblock waiters even on failure
            logger.info("SlideController worker exiting")

    def _start_powerpoint(self) -> None:
        # Before the browser, so the audience window opens above the shows.
        if not self._ppt_index:
            return
        try:
            shows = PowerPointShows([self.slide_urls[i] for i in self._ppt_index])
            shows.start()
        except ImportError as exc:
            logger.error("comtypes is not installed: %s", exc)
            self.deck_problems.append(
                "comtypes が未インストールです。`pip install comtypes` を実行してください")
            return
        except Exception as exc:  # noqa: BLE001 — the other decks must still run
            logger.error("PowerPoint を操作できません: %s", exc, exc_info=True)
            self.deck_problems.append(f"PowerPoint を操作できません: {exc}")
            return
        self._ppt = shows
        self.deck_problems.extend(shows.problems)

    def _tend_powerpoint(self) -> None:
        """Keep the PowerPoint shows open and in place (every loop turn)."""
        if self._ppt is None:
            return
        try:
            if self._ppt.ensure_running():
                self._notify_reopened()
                if self._shares_console_screen:
                    self._console_covered.set()
            if self._window is not None:
                self._ppt.align(self._window)
        except Exception as exc:  # noqa: BLE001
            logger.error("PowerPoint の表示を維持できませんでした: %s", exc, exc_info=True)

    def _show_layer(self, page) -> None:
        """Match the window to the shown deck: a see-through page above a
        PowerPoint show, an opaque one otherwise (Google deck, video)."""
        if self._ppt is None or self._window is None:
            return
        n = self._ppt_index.get(self._deck)
        see_through = (self._mode == "slides" and n is not None
                       and self._ppt.is_available(n))
        if n is not None:
            self._ppt.bring_to_front(n)
            self._ppt.align(self._window)
        page.evaluate("on => window.asfSeeThrough(on)", see_through)
        self._window.set_see_through(see_through)

    def _notify_reopened(self) -> None:
        if self.on_reopened is None:
            return
        try:
            self.on_reopened()
        except Exception as exc:  # noqa: BLE001
            logger.error("on_reopened callback raised: %s", exc, exc_info=True)

    def _open_screen(self, p):
        """Launch Chromium with the audience window and load every deck.
        Returns ``(context, page)``."""
        params = []
        if self.slide_urls:
            # The page keeps an empty frame for a PowerPoint deck.
            embed_urls = ["pptx" if i in self._ppt_index else to_embed_url(u)
                          for i, u in enumerate(self.slide_urls)]
            params = [("src", u) for u in embed_urls]
            for i, u in enumerate(self.slide_urls):
                logger.info("Opening audience screen with deck %d: %s", i + 1, u)
        else:
            logger.info("Opening audience screen without slides (video only)")
        if not self.status_overlay:
            # A page parameter, not a later call, so a reopened window is
            # born without the overlay too.
            params.append(("overlay", "0"))
            logger.info("Audience screen without the status overlay")
        host_url = HOST_HTML.as_uri()
        if params:
            host_url += "?" + urlencode(params)

        args = [
            # An app window has no tabs or address bar, so no URL is ever
            # shown to the audience. Playwright can only get one as the
            # startup window of a persistent context (browser.new_context()
            # always opens ordinary windows), hence one Chromium per window.
            f"--app={host_url}",
            "--start-maximized",
            # Reduce automation banner / detection so Google Slides
            # behaves like a normal user session.
            "--disable-blink-features=AutomationControlled",
        ]
        if self._ppt is not None:
            # Required for the see-through window (SeeThroughWindow).
            args.append("--disable-direct-composition")
        size = {"no_viewport": True} if self.viewport is None else {"viewport": self.viewport}
        # "" = a temporary profile that Playwright deletes on close.
        context = p.chromium.launch_persistent_context(
            "", headless=self.headless, args=args, **size)
        page = context.pages[0]
        page.wait_for_function("() => window.asfSlidesLoaded !== undefined")
        self._shares_console_screen = bool(self._place_on_projector(context, page))
        if self.slide_urls:
            self._wait_slides_loaded(page, startup=True)
        if self._ppt is not None:
            title = f"audio-score-follower {uuid.uuid4().hex[:8]}"
            page.evaluate("t => { document.title = t; }", title)
            page.wait_for_timeout(300)  # until the window title follows
            self._window = SeeThroughWindow(title)
            page.evaluate("() => { document.title = 'audio-score-follower'; }")
            self._show_layer(page)
        if self._shares_console_screen:
            self._console_covered.set()
        return context, page

    def _reopen(self, p, context):
        """The audience window was closed: open it again and restore it."""
        logger.warning("スライド画面が閉じられました。開き直します")
        try:
            context.close()  # whatever is left of the old window
        except Exception:  # noqa: BLE001
            pass
        context, page = self._open_screen(p)
        self._restore(page)
        logger.warning("スライド画面を開き直し、表示を復元しました")
        self._notify_reopened()
        return context, page

    def _restore(self, page) -> None:
        """Put a freshly opened screen back to the recorded state."""
        for deck, keys in self._presses.items():
            if not keys or deck in self._ppt_index:
                continue
            page.evaluate("i => window.asfShowDeck(i)", deck)
            _focus_slides(page)
            for key in keys:
                page.keyboard.press(key)
                page.wait_for_timeout(_REPLAY_GAP_MS)
            logger.info("Restored deck %d (%d key presses)", deck + 1, len(keys))
        page.evaluate("i => window.asfShowDeck(i)", self._deck)
        page.evaluate("m => window.asfSetMode(m)", self._mode)
        if self._mode == "video":
            self._restore_video(page)
        else:
            _focus_slides(page)
        self._show_layer(page)
        if self._last_view is not None:
            page.evaluate("v => window.asfUpdate(v)", self._last_view)

    def _restore_video(self, page) -> None:
        kind, *rest = self._shown
        if kind == "black":
            page.evaluate("() => window.asfBlack()")
        elif kind == "end":
            page.evaluate("u => window.asfHoldEnd(u)", _video_uri(rest[0]))
        elif kind == "at":
            page.evaluate("([u, t]) => window.asfHoldAt(u, t)", [_video_uri(rest[0]), rest[1]])
        else:
            # Still playing (or finished while the window was closed — the
            # page then shows the last frame): carry on from where the
            # audience would be by now, not from the top.
            path, t0 = rest
            page.evaluate(
                "([u, t]) => window.asfPlay(u, null, t)",
                [_video_uri(path), time.monotonic() - t0],
            )

    def _apply(self, page, op: str, arg) -> None:
        """Apply one queued command. The state it leads to is recorded
        first, so a window that dies mid-command still reopens showing
        what was meant."""
        if op == "press" and self._deck in self._ppt_index:
            if self._ppt is not None:
                self._ppt.press(self._ppt_index[self._deck], arg)
        elif op == "press":
            self._presses.setdefault(self._deck, []).append(arg)
            # Re-focus every time: key events only reach the
            # deck while its iframe holds focus.
            _focus_slides(page)
            page.keyboard.press(arg)
            logger.info("Sent key press: %s", arg)
        elif op == "panel":
            with self._view_lock:
                view, self._pending_view = self._pending_view, None
            if view is not None:
                self._last_view = view
                page.evaluate("v => window.asfUpdate(v)", view)
        elif op == "reset":
            if self._mode == "video":
                self._shown = ("black",)
                page.evaluate("() => window.asfBlack()")
                logger.info("Video reset to black")
            elif self._deck in self._ppt_index:
                if self._ppt is not None:
                    self._ppt.reset(self._ppt_index[self._deck])
                logger.info("PowerPoint reset to the first slide")
            else:
                self._presses[self._deck] = []
                page.evaluate("() => window.asfResetSlides()")
                self._wait_slides_loaded(page)
                logger.info("Slides reset to slide 1")
        elif op == "deck":
            self._deck = arg
            page.evaluate("i => window.asfShowDeck(i)", arg)
            if self._mode == "slides":
                _focus_slides(page)
            self._show_layer(page)
            logger.info("Showing deck %d", arg + 1)
        elif op == "mode":
            self._mode = arg
            page.evaluate("m => window.asfSetMode(m)", arg)
            if arg == "video":
                self._shown = ("black",)
                page.evaluate("() => window.asfBlack()")
            else:
                _focus_slides(page)
            self._show_layer(page)
            logger.info("Audience screen mode: %s", arg)
        elif op == "play":
            path, next_path = arg
            self._shown = ("play", path, time.monotonic())
            res = page.evaluate(
                "([u, n]) => window.asfPlay(u, n)",
                [_video_uri(path), _video_uri(next_path) if next_path else None],
            )
            if res["error"]:
                logger.error("動画を再生できません: %s (%s)", path, res["error"])
            else:
                logger.info("Playing video: %s", Path(path).name)
            if res["cut"]:
                # The scene was longer than this performance's
                # gap between triggers: shorten the file.
                logger.warning(
                    "前のシーンが終わる前に次のシーンへ切り替えました "
                    "(→ %s)。前のシーン動画を短くすることを検討してください",
                    Path(path).name,
                )
        elif op == "hold":
            self._shown = ("black",) if arg is None else ("end", arg)
            if arg is None:
                page.evaluate("() => window.asfBlack()")
                logger.info("Video held on black")
            else:
                res = page.evaluate("u => window.asfHoldEnd(u)", _video_uri(arg))
                if res["error"]:
                    logger.error("動画の最終フレームを表示できません: %s (%s)",
                                 arg, res["error"])
                else:
                    logger.info("Holding last frame of: %s", Path(arg).name)
        elif op == "hold_start":
            self._shown = ("at", arg, 0.0)
            res = page.evaluate("([u, t]) => window.asfHoldAt(u, t)", [_video_uri(arg), 0.0])
            if res["error"]:
                logger.error("動画の冒頭を表示できません: %s (%s)", arg, res["error"])
            else:
                logger.info("Holding first frame of: %s", Path(arg).name)
        elif op == "pause":
            pos = page.evaluate("() => window.asfPause()")
            if pos is not None and self._shown[0] in ("play", "at"):
                self._shown = ("at", self._shown[1], pos)
                logger.info("Video paused at %.1fs", pos)
        else:
            logger.warning("Unknown slide controller command: %s", op)

    def _probe_videos(self, page) -> None:
        """Check every scene video decodes in this browser; log durations."""
        for path in self.videos:
            res = page.evaluate("u => window.asfProbe(u)", _video_uri(path))
            if res["ok"]:
                self.video_durations[path] = res["duration"]
                logger.info("Video OK: %s (%.1fs)", Path(path).name, res["duration"])
            else:
                self.video_problems.append(f"{Path(path).name}: {res['error']}")
                logger.error("動画を再生できません: %s (%s)", path, res["error"])

    @staticmethod
    def _wait_slides_loaded(page, *, startup: bool = False) -> None:
        """Block until the deck iframe(s) have loaded, then focus the shown one.

        At startup this waits for every deck (they load in parallel);
        after a reset, only for the reloaded one.
        """
        # page.evaluate has no timeout of its own; a load that never fires
        # (network down) must not hang the worker forever.
        loaded = page.evaluate(
            """() => Promise.race([window.asfSlidesLoaded.then(() => true),
                new Promise(resolve => setTimeout(() => resolve(false), 20000))])"""
        )
        if not loaded:
            if startup:
                flags = page.evaluate("() => window.asfDeckLoaded")
                late = [str(i + 1) for i, ok in enumerate(flags) if not ok]
                logger.warning(
                    "スライドの読み込みが 20 秒以内に完了しませんでした (デッキ %s)",
                    ", ".join(late),
                )
            else:
                logger.warning("スライドの読み込みが 20 秒以内に完了しませんでした")
        # The viewer builds its slide DOM after the iframe load event.
        page.wait_for_timeout(1500)
        _focus_slides(page)

    @staticmethod
    def _place_on_projector(context, page) -> bool:
        """Go fullscreen on the external monitor, or on the only screen.

        Returns True when that is the operator console's screen too.

        Launch flags (--kiosk / --start-fullscreen) are ignored under
        Playwright, so this goes through CDP. getScreenDetails() reports
        screens in the same DIP coordinates setWindowBounds takes, so
        Windows display scaling needs no conversion. Non-fatal: on any
        failure the slides still work in a normal window.
        """
        try:
            cdp = context.new_cdp_session(page)
            # Pre-grant so Chromium never shows the "manage windows on all
            # your displays" prompt — nobody is at this window to answer it,
            # and getScreenDetails() waits on it. No browserContextId: a
            # persistent context is Chromium's default one, and naming it
            # is an error (Playwright's grant_permissions does not know
            # this permission).
            cdp.send("Browser.grantPermissions", {"permissions": ["windowManagement"]})
            # Last-resort guard: if the call still never settles, give up
            # after a few seconds and stay windowed instead of hanging.
            screens = page.evaluate(
                """() => Promise.race([
                    window.getScreenDetails().then(d => d.screens.map(s => ({
                        left: s.left, top: s.top, width: s.width, height: s.height,
                        isPrimary: s.isPrimary, isInternal: s.isInternal, label: s.label }))),
                    new Promise(resolve => setTimeout(() => resolve(null), 5000)),
                ])"""
            )
            if screens is None:
                logger.warning("モニター情報の取得がタイムアウトしました。全画面にしません")
                return False
            target = pick_presentation_screen(screens)
            shared = target is None
            if shared:
                target = screens[0]
            window_id = cdp.send("Browser.getWindowForTarget")["windowId"]
            # A maximized window cannot be moved; restore it first.
            for bounds in (
                {"windowState": "normal"},
                {"left": target["left"] + 50, "top": target["top"] + 50,
                 "width": 800, "height": 600},
                {"windowState": "fullscreen"},
            ):
                cdp.send("Browser.setWindowBounds", {"windowId": window_id, "bounds": bounds})
            logger.info("Audience screen fullscreen on %s: %s",
                        "the only screen" if shared else "external monitor", target)
            return shared
        except Exception as exc:  # noqa: BLE001
            logger.warning("聴衆画面の全画面表示に失敗しました: %s", exc, exc_info=True)
            return False

    def __repr__(self) -> str:  # pragma: no cover — debugging aid
        alive = self._thread is not None and self._thread.is_alive()
        return f"SlideController(urls={self.slide_urls!r}, running={alive})"


def _video_uri(path: str) -> str:
    # host.html is itself a file:// page, so file:// videos are same-origin.
    return Path(path).resolve().as_uri()


def _screen_alive(page) -> bool:
    """Whether the audience window is still open.

    is_closed() alone never turns True while the worker
    idles: the sync API only processes Playwright's events (page closed,
    browser gone) during a call, and an idle loop makes none. The no-op
    evaluate is that call, and it raises once the page is gone.
    """
    if page.is_closed():
        return False
    try:
        page.evaluate("1")
    except Exception:  # noqa: BLE001
        return False
    return not page.is_closed()


def _focus_slides(page) -> None:
    # focus(), never click(): a click inside the embed viewer advances the
    # deck by one slide.
    page.locator("#decks .deck.active").focus()


class NullSlideController:
    """No-op slide controller used when --slide-url is omitted (dry-run / test mode)."""

    def start(self) -> None:
        logger.info("[dry-run] SlideController: start (no browser)")

    def wait_ready(self, timeout: float = 30.0) -> bool:  # noqa: ARG002
        return True

    def stop(self) -> None:
        logger.info("[dry-run] SlideController: stop")

    def update_panel(self, view: dict) -> None:  # noqa: ARG002
        return None

    def reset_to_first(self) -> None:
        return None

    def show_deck(self, index: int) -> None:  # noqa: ARG002
        return None

    def set_mode(self, mode: str) -> None:  # noqa: ARG002
        return None

    def play_video(self, path: str, next_path: Optional[str] = None) -> None:  # noqa: ARG002
        return None

    def hold_video_end(self, path: Optional[str]) -> None:  # noqa: ARG002
        return None

    def hold_video_start(self, path: str) -> None:  # noqa: ARG002
        return None

    def pause_video(self) -> None:
        return None

    def take_console_covered(self) -> bool:
        return False

    video_problems: tuple = ()
    deck_problems: tuple = ()
    video_durations: dict = {}

    def press(self, action: str) -> None:
        # No log here — the canonical "slide press" log is emitted by
        # TriggerEngine.execute_action so it can include the source tag
        # (manual/auto) and the triggering measure.
        return None

    @property
    def last_error(self) -> None:
        return None
