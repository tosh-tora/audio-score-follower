"""Audience window closed mid-performance (Issue #64).

The SlideController worker must notice the closed page, open the screen
again and restore what the audience saw. Playwright is replaced by fakes
(``playwright.sync_api`` is stubbed in ``sys.modules``) so the real
``_run`` loop runs on its thread without a browser.
"""

from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from audio_score_follower.core import slide_controller as sc_mod
from audio_score_follower.core.slide_controller import SlideController


class _FakeLocator:
    def focus(self) -> None:
        pass


class _FakeKeyboard:
    def __init__(self, page: "_FakePage") -> None:
        self.page = page

    def press(self, key: str) -> None:
        if self.page.closed:
            raise RuntimeError("Target page has been closed")
        self.page.calls.append(("press", key))


class _FakePage:
    def __init__(self) -> None:
        self.closed = False
        self.calls: list[tuple] = []
        self.keyboard = _FakeKeyboard(self)

    def is_closed(self) -> bool:
        return self.closed

    def evaluate(self, js: str, arg=None):
        if self.closed:
            raise RuntimeError("Target page has been closed")
        self.calls.append(("eval", js, arg))
        if "asfPlay" in js or "asfHold" in js:
            return {"error": None, "cut": False}
        if "asfPause" in js:
            return 12.5
        return None

    def locator(self, _sel: str) -> _FakeLocator:
        return _FakeLocator()

    def wait_for_function(self, _js: str) -> None:
        pass

    def wait_for_timeout(self, _ms: int) -> None:
        pass


class _FakeContext:
    """A persistent context: one Chromium with its one app window."""

    def __init__(self, args: list[str]) -> None:
        self.args = args
        self.pages = [_FakePage()]

    def close(self) -> None:
        self.pages[0].closed = True


class _FakePlaywright:
    def __init__(self) -> None:
        self.contexts: list[_FakeContext] = []
        self.chromium = self

    def launch_persistent_context(self, _profile: str, *, args, **_kw) -> _FakeContext:
        self.contexts.append(_FakeContext(args))
        return self.contexts[-1]

    def __enter__(self):
        return self

    def __exit__(self, *_exc) -> None:
        pass

    @property
    def pages(self) -> list[_FakePage]:
        return [p for c in self.contexts for p in c.pages]


@pytest.fixture
def fake_pw(monkeypatch):
    pw = _FakePlaywright()
    mod = types.ModuleType("playwright.sync_api")
    mod.sync_playwright = lambda: pw
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", mod)
    # Window placement and deck loading talk to real Chromium; not under test.
    monkeypatch.setattr(SlideController, "_place_on_projector", staticmethod(lambda c, p: None))
    monkeypatch.setattr(SlideController, "_wait_slides_loaded", staticmethod(lambda p, startup=False: None))
    return pw


def _wait_until(cond, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def _drain(sc: SlideController) -> None:
    _wait_until(lambda: sc._command_queue.empty())
    time.sleep(0.1)  # let the last dequeued command finish


def _presses(page: _FakePage) -> list[str]:
    return [c[1] for c in page.calls if c[0] == "press"]


def _start(fake_pw, **kw) -> tuple[SlideController, threading.Event]:
    reopened = threading.Event()
    sc = SlideController(
        slide_urls=["https://docs.google.com/presentation/d/A/edit",
                    "https://docs.google.com/presentation/d/B/edit"],
        on_reopened=reopened.set, **kw,
    )
    sc.start()
    assert sc.wait_ready(3.0)
    return sc, reopened


def test_closed_window_reopens_with_deck_position_and_panel(fake_pw):
    sc, reopened = _start(fake_pw)
    try:
        sc.press("right")
        sc.press("right")
        sc.show_deck(1)
        sc.press("right")
        sc.update_panel({"measure": "12"})
        _drain(sc)

        first = fake_pw.pages[0]
        first.closed = True
        assert reopened.wait(3.0)

        new = fake_pw.pages[-1]
        assert new is not first
        # Each deck gets its own key sequence back, then deck 2 is shown.
        evals = [c for c in new.calls if c[0] in ("eval", "press")]
        assert ("eval", "i => window.asfShowDeck(i)", 0) in evals
        assert _presses(new) == ["ArrowRight", "ArrowRight", "ArrowRight"]
        shows = [c[2] for c in evals if c[0] == "eval" and "asfShowDeck" in c[1]]
        assert shows[-1] == 1
        assert ("eval", "v => window.asfUpdate(v)", {"measure": "12"}) in evals
    finally:
        sc.stop()


def test_reset_clears_the_replayed_presses(fake_pw):
    sc, reopened = _start(fake_pw)
    try:
        sc.press("right")
        sc.press("right")
        sc.reset_to_first()
        sc.press("right")
        _drain(sc)

        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        assert _presses(fake_pw.pages[-1]) == ["ArrowRight"]
    finally:
        sc.stop()


def _video_evals(page: _FakePage) -> list[tuple]:
    return [c for c in page.calls if c[0] == "eval" and "asf" in c[1]
            and ("Play" in c[1] or "Hold" in c[1] or "Black" in c[1])]


def test_video_mode_restores_held_last_frame(fake_pw, tmp_path):
    clip = tmp_path / "scene1.mp4"
    sc, reopened = _start(fake_pw)
    try:
        sc.set_mode("video")
        sc.hold_video_end(str(clip))
        _drain(sc)

        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        evals = fake_pw.pages[-1].calls
        assert ("eval", "m => window.asfSetMode(m)", "video") in evals
        assert ("eval", "u => window.asfHoldEnd(u)", clip.resolve().as_uri()) in evals
    finally:
        sc.stop()


def test_playing_video_resumes_where_it_would_be(fake_pw, tmp_path):
    # A playing video is resumed at its elapsed time, not from the top
    # (a 10-minute playback movement must not restart mid-concert). One
    # that finished meanwhile is clamped to its last frame by the page.
    clip = tmp_path / "movement3.mp4"
    sc, reopened = _start(fake_pw)
    try:
        sc.set_mode("video")
        sc.play_video(str(clip))
        _drain(sc)
        time.sleep(0.3)

        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        last = _video_evals(fake_pw.pages[-1])[-1]
        assert last[1] == "([u, t]) => window.asfPlay(u, null, t)"
        uri, offset = last[2]
        assert uri == clip.resolve().as_uri()
        assert offset >= 0.3
    finally:
        sc.stop()


def test_first_frame_and_paused_frame_are_restored(fake_pw, tmp_path):
    clip = tmp_path / "movement3.mp4"
    sc, reopened = _start(fake_pw)
    try:
        sc.set_mode("video")
        sc.hold_video_start(str(clip))
        _drain(sc)
        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        last = _video_evals(fake_pw.pages[-1])[-1]
        assert last == ("eval", "([u, t]) => window.asfHoldAt(u, t)",
                        [clip.resolve().as_uri(), 0.0])

        reopened.clear()
        sc.play_video(str(clip))
        sc.pause_video()  # the fake page reports 12.5 s
        _drain(sc)
        fake_pw.pages[-1].closed = True
        assert reopened.wait(3.0)
        last = _video_evals(fake_pw.pages[-1])[-1]
        assert last == ("eval", "([u, t]) => window.asfHoldAt(u, t)",
                        [clip.resolve().as_uri(), 12.5])
    finally:
        sc.stop()


def test_commands_sent_while_closed_apply_after_restore(fake_pw):
    sc, reopened = _start(fake_pw)
    try:
        fake_pw.pages[0].closed = True
        sc.press("right")
        assert reopened.wait(3.0)
        _drain(sc)
        assert _presses(fake_pw.pages[-1]) == ["ArrowRight"]
    finally:
        sc.stop()


def test_failed_reopen_is_retried(fake_pw, monkeypatch):
    monkeypatch.setattr(sc_mod, "_REOPEN_RETRY_SEC", 0.1)
    sc, reopened = _start(fake_pw)
    try:
        real_open = sc._open_screen
        fails = {"n": 1}

        def flaky(p):
            if fails["n"]:
                fails["n"] -= 1
                raise RuntimeError("launch failed")
            return real_open(p)

        sc._open_screen = flaky
        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        assert fails["n"] == 0
    finally:
        sc.stop()


def test_no_reopen_after_stop(fake_pw):
    sc, reopened = _start(fake_pw)
    sc.stop()
    n_pages = len(fake_pw.pages)
    fake_pw.pages[0].closed = True
    time.sleep(0.4)
    assert not reopened.is_set()
    assert len(fake_pw.pages) == n_pages


def _goto_urls(fake_pw) -> list[str]:
    # --app: the window without an address bar.
    return [next(a for a in c.args if a.startswith("--app=")) for c in fake_pw.contexts]


def test_overlay_is_shown_by_default(fake_pw):
    sc, _ = _start(fake_pw)
    try:
        assert all("overlay=" not in u for u in _goto_urls(fake_pw))
    finally:
        sc.stop()


def test_no_status_overlay_holds_for_a_reopened_window(fake_pw):
    # --no-status-overlay はページの引数で渡すので、開き直した画面にも効く
    sc, reopened = _start(fake_pw, status_overlay=False)
    try:
        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        urls = _goto_urls(fake_pw)
        assert len(urls) == 2 and all("overlay=0" in u for u in urls)
    finally:
        sc.stop()


class _FakeCdp:
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    def send(self, method: str, params=None):
        self.sent.append((method, params))
        return {"windowId": 7}


_LAPTOP = {"left": 0, "top": 0, "width": 1280, "height": 800, "isPrimary": True, "isInternal": True}
_PROJECTOR = {**_LAPTOP, "left": 1280, "isPrimary": False, "isInternal": False}


@pytest.mark.parametrize("screens, left, shared", [
    ([_LAPTOP], 0, True), ([_LAPTOP, _PROJECTOR], 1280, False)])
def test_goes_fullscreen_with_and_without_a_projector(screens, left, shared):
    cdp = _FakeCdp()
    context = types.SimpleNamespace(new_cdp_session=lambda _p: cdp)
    page = types.SimpleNamespace(evaluate=lambda _js: screens)
    assert SlideController._place_on_projector(context, page) is shared
    # Naming a context fails for the default one, which --app windows use.
    assert cdp.sent[0] == ("Browser.grantPermissions", {"permissions": ["windowManagement"]})
    bounds = [p["bounds"] for m, p in cdp.sent if m == "Browser.setWindowBounds"]
    assert bounds[1]["left"] == left + 50
    assert bounds[-1] == {"windowState": "fullscreen"}


@pytest.mark.parametrize("shared", [True, False])
def test_console_is_told_when_the_screen_opens_on_top_of_it(fake_pw, monkeypatch, shared):
    monkeypatch.setattr(SlideController, "_place_on_projector", staticmethod(lambda c, p: shared))
    sc, reopened = _start(fake_pw)
    try:
        assert sc.take_console_covered() is shared
        assert sc.take_console_covered() is False  # once per opening
        fake_pw.pages[0].closed = True
        assert reopened.wait(3.0)
        assert sc.take_console_covered() is shared
    finally:
        sc.stop()
