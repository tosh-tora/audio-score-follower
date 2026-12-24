"""PowerPoint decks: stepping rules, recovery, and SlideController routing.

PowerPoint is replaced by a fake that copies the behaviour measured on
the real one: a step sent during a slide transition only completes it, a
step sent during an animation may be swallowed, and stepping past the
last slide shows the black end screen. Win32 calls are stubbed, so these
run without Windows.
"""

from __future__ import annotations

import pytest

from audio_score_follower.core import powerpoint_show as pp
from audio_score_follower.core import slide_controller as sc_mod
from audio_score_follower.core.powerpoint_show import PowerPointShows

from tests.test_slide_screen_recovery import _drain, _wait_until, fake_pw  # noqa: F401


class _Obj:
    def __init__(self, **kw) -> None:
        self.__dict__.update(kw)


class _FakeView:
    """clicks[i] = animation clicks on slide i+1."""

    def __init__(self, clicks, transitions=()) -> None:
        self.clicks, self.transitions = clicks, set(transitions)
        self.slide, self.click, self.State = 1, 0, 1
        self.in_transition = False
        self.swallow = 0

    @property
    def CurrentShowPosition(self):
        return 0 if self.in_transition else self.slide

    @property
    def Slide(self):
        return _Obj(SlideIndex=self.slide)

    def GetClickIndex(self):
        return self.click

    def GetClickCount(self):
        return 0 if self.in_transition else self.clicks[self.slide - 1]

    def Next(self):
        if self.in_transition:
            self.in_transition = False
        elif self.swallow:
            self.swallow -= 1
        elif self.click < self.clicks[self.slide - 1]:
            self.click += 1
        elif self.slide == len(self.clicks):
            self.State = 5
        else:
            self.slide, self.click = self.slide + 1, 0
            self.in_transition = self.slide in self.transitions

    def Previous(self):
        if self.State == 5:
            self.State = 1
        elif self.click:
            self.click -= 1
        elif self.slide > 1:
            self.slide -= 1
            self.click = self.clicks[self.slide - 1]

    def GotoSlide(self, slide, _reset):
        self.slide, self.click = slide, 0
        self.in_transition = slide in self.transitions

    def GotoClick(self, click):
        assert not self.in_transition
        self.click = click


class _FakePowerPoint:
    def __init__(self, clicks, transitions=(), hidden=(), visible=False, opened=0) -> None:
        self.clicks, self.transitions, self.hidden = clicks, transitions, hidden
        self.Visible = visible
        self.windows: list[int] = []
        self.shows: list[_Obj] = []
        self.quit = False
        self.dead = False
        self.count = opened
        app = self

        class Presentations:
            @property
            def Count(self):
                if app.dead:
                    raise OSError("RPC server unavailable")
                return app.count

            def Open(self, path, read_only, untitled, with_window):
                assert (read_only, untitled, with_window) == (-1, -1, 0)
                return app._presentation(path)

        self.Presentations = Presentations()

    def Quit(self):
        self.quit = True

    def _presentation(self, path):
        if "broken" in path:
            raise OSError("cannot open")
        self.count += 1
        view = _FakeView(self.clicks, self.transitions)

        def run():
            hwnd = max(self.windows, default=100) + 1
            self.windows.append(hwnd)
            window = _Obj(View=view, Active=True, hwnd=hwnd)
            for other in self.shows:
                other.Active = False

            def activate():
                for other in self.shows:
                    other.Active = other is window
            window.Activate = activate
            self.shows.append(window)
            return window

        def close():
            self.count -= 1
        return _Obj(
            Slides=_Obj(Count=len(self.clicks), Item=lambda i: _Obj(
                SlideShowTransition=_Obj(Hidden=-1 if i in self.hidden else 0))),
            SlideShowSettings=_Obj(Run=run), Close=close, Saved=0,
        )


@pytest.fixture
def start(monkeypatch):
    """start(paths, **fake) → (PowerPointShows, current fake app)."""
    apps: list[_FakePowerPoint] = []

    def _start(paths=("a.pptx",), **kw):
        def new_app():
            apps.append(_FakePowerPoint(**kw))
            return apps[-1]
        monkeypatch.setattr(pp, "_new_application", new_app)
        monkeypatch.setattr(pp, "_use_physical_pixels", lambda: None)
        monkeypatch.setattr(pp, "_find_windows", lambda *_a, **_k: list(apps[-1].windows))
        monkeypatch.setattr(pp, "_is_window", lambda h: h in apps[-1].windows)
        monkeypatch.setitem(__import__("sys").modules, "comtypes", _Obj(CoInitialize=lambda: None))
        shows = PowerPointShows(list(paths))
        shows.start()
        return shows, apps
    return _start


def _right(shows, n=1, deck=0):
    for _ in range(n):
        shows.press(deck, "ArrowRight")
    return shows._shows[deck].position


def test_each_press_is_one_click_even_during_a_transition(start):
    shows, _ = start(clicks=[2, 1], transitions=[2])
    assert _right(shows, 2) == (1, 2)
    assert _right(shows) == (2, 0)  # its transition is playing now
    assert _right(shows) == (2, 1)


def test_a_press_swallowed_by_a_running_animation_is_sent_again(start):
    shows, apps = start(clicks=[2, 0])
    apps[0].shows[0].View.swallow = 1
    assert _right(shows) == (1, 1)


def test_stays_on_the_last_visible_slide(start):
    shows, apps = start(clicks=[0, 1, 0], hidden=[3])
    assert _right(shows, 5) == (2, 1)
    assert apps[0].shows[0].View.State == 1


def test_left_and_reset(start):
    shows, _ = start(clicks=[1, 0])
    _right(shows, 2)
    shows.press(0, "ArrowLeft")
    assert shows._shows[0].position == (1, 1)
    shows.reset(0)
    assert shows._shows[0].position == (1, 0)


def test_only_the_active_show_animates_so_the_shown_deck_is_activated(start):
    shows, apps = start(["a.pptx", "b.pptx"], clicks=[1])
    a, b = apps[0].shows
    assert b.Active and not a.Active
    shows.bring_to_front(0)
    assert a.Active
    _right(shows, deck=1)
    assert b.Active


def test_closed_show_comes_back_at_its_animation_step(start):
    shows, apps = start(clicks=[1, 3], transitions=[2])
    assert _right(shows, 4) == (2, 2)
    apps[0].windows.clear()
    assert shows.ensure_running()
    view = shows._shows[0].view
    assert (view.slide, view.click) == (2, 2)
    assert not shows.ensure_running()


def test_dead_powerpoint_is_restarted_for_every_deck(start):
    shows, apps = start(["a.pptx", "b.pptx"], clicks=[2])
    _right(shows, 1, deck=0)
    _right(shows, 2, deck=1)
    apps[0].windows.clear()
    apps[0].dead = True
    assert shows.ensure_running()
    assert len(apps) == 2
    assert [s.view.click for s in shows._shows] == [1, 2]


def test_broken_deck_is_reported_and_the_others_run(start):
    shows, _ = start(["broken.pptx", "b.pptx"], clicks=[1])
    assert len(shows.problems) == 1 and "broken.pptx" in shows.problems[0]
    assert not shows.is_available(0)
    shows.press(0, "ArrowRight")  # logged, not raised
    assert _right(shows, deck=1) == (1, 1)
    assert not shows.ensure_running()  # not retried forever


@pytest.mark.parametrize("visible, opened, quits", [
    (False, 0, True), (True, 0, False), (True, 1, False)])
def test_only_our_own_powerpoint_is_quit(start, visible, opened, quits):
    shows, apps = start(clicks=[0], visible=visible, opened=opened)
    shows.close()
    assert apps[0].quit is quits
    assert apps[0].count == opened


# ---- SlideController routing

class _FakeShows:
    def __init__(self, paths) -> None:
        self.paths, self.calls, self.problems = list(paths), [], []
        self.lost = False

    def start(self): self.calls.append(("start",))
    def close(self): self.calls.append(("close",))
    def is_available(self, _i): return True
    def bring_to_front(self, i): self.calls.append(("front", i))
    def align(self, _w): pass
    def press(self, i, key): self.calls.append(("press", i, key))
    def reset(self, i): self.calls.append(("reset", i))

    def ensure_running(self):
        lost, self.lost = self.lost, False
        return lost


class _FakeWindow:
    def __init__(self, _title) -> None:
        self.states: list[bool] = []

    def set_see_through(self, on): self.states.append(on)


@pytest.fixture
def mixed(fake_pw, monkeypatch):  # noqa: F811
    """A controller with deck 0 = Google, deck 1 = PowerPoint."""
    monkeypatch.setattr(sc_mod, "PowerPointShows", _FakeShows)
    monkeypatch.setattr(sc_mod, "SeeThroughWindow", _FakeWindow)
    reopened: list[int] = []
    sc = sc_mod.SlideController(
        ["https://docs.google.com/presentation/d/A/edit", "C:/d/b.pptx"],
        on_reopened=lambda: reopened.append(1))
    sc.start()
    assert sc.wait_ready(3.0)
    yield sc, fake_pw, reopened
    sc.stop()


def test_presses_go_to_the_shown_kind_of_deck(mixed):
    sc, pw, _ = mixed
    sc.press("right")
    sc.show_deck(1)
    sc.press("right")
    sc.press("left")
    sc.reset_to_first()
    _drain(sc)
    assert [c for c in pw.pages[0].calls if c[0] == "press"] == [("press", "ArrowRight")]
    assert [c for c in sc._ppt.calls if c[0] in ("press", "reset")] == [
        ("press", 0, "ArrowRight"), ("press", 0, "ArrowLeft"), ("reset", 0)]


def test_window_is_see_through_only_over_a_powerpoint_deck(mixed):
    sc, _, _ = mixed
    sc.show_deck(1)
    sc.set_mode("video")
    sc.set_mode("slides")
    sc.show_deck(0)
    _drain(sc)
    assert sc._window.states == [False, True, False, True, False]


def test_reopened_window_does_not_replay_powerpoint(mixed):
    sc, pw, reopened = mixed
    sc.show_deck(1)
    sc.press("right")
    _drain(sc)
    pw.pages[0].closed = True
    _wait_until(lambda: reopened)
    assert [c for c in sc._ppt.calls if c[0] == "press"] == [("press", 0, "ArrowRight")]
    assert sc._window.states[-1] is True


def test_reopened_show_is_announced(mixed):
    sc, _, reopened = mixed
    sc._ppt.lost = True
    _wait_until(lambda: reopened)


def test_missing_comtypes_tells_the_operator_what_to_install(monkeypatch):
    class _NoComtypes(_FakeShows):
        def start(self): raise ModuleNotFoundError("No module named 'comtypes'")
    monkeypatch.setattr(sc_mod, "PowerPointShows", _NoComtypes)
    sc = sc_mod.SlideController(["C:/d/b.pptx"])
    sc._start_powerpoint()
    assert "pip install comtypes" in sc.deck_problems[0]


def test_powerpoint_missing_leaves_google_decks_working(fake_pw, monkeypatch):  # noqa: F811
    class _NoPowerPoint(_FakeShows):
        def start(self): raise OSError("クラスが登録されていません")
    monkeypatch.setattr(sc_mod, "PowerPointShows", _NoPowerPoint)
    sc = sc_mod.SlideController(["https://docs.google.com/presentation/d/A/edit", "C:/d/b.pptx"])
    sc.start()
    try:
        assert sc.wait_ready(3.0)
        assert sc.last_error is None and "PowerPoint" in sc.deck_problems[0]
        sc.show_deck(1)
        sc.press("right")  # nothing to press; must not raise or reach Google
        sc.show_deck(0)
        sc.press("right")
        _drain(sc)
        assert [c for c in fake_pw.pages[0].calls if c[0] == "press"] == [("press", "ArrowRight")]
    finally:
        sc.stop()
