#!/usr/bin/env python3
"""
powerpoint_show.py - PowerPoint slide shows under the audience window

A ``.pptx`` deck is shown by PowerPoint itself (animations, transitions
and embedded media included) and driven over COM, so no key press or
window focus is involved. The audience window (core/slide_controller.py)
stays on top of it as a see-through layer that carries Berlioz and the
tracking status: ``SeeThroughWindow`` keys its background colour out.

Both classes belong to the slide-controller worker thread: COM objects
are only valid in the thread that created them.

Window layering
---------------
PowerPoint refuses to be made topmost (SetWindowPos reports success but
the style does not stick), so the pair cannot simply be pinned. Instead
``PowerPointShows.align`` is called several times a second and keeps every
show directly below the audience window, at the size of its page area.
That also makes a show follow the audience window when it is moved, and
puts it back below if somebody clicked it to the front.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from pathlib import Path
from typing import Callable, Optional, Sequence

logger = logging.getLogger(__name__)

# Background colour of the see-through page (host.html: body.see-through).
# Near-black, so the antialiased edges of the overlay blend into a dark
# rim instead of a coloured fringe; not pure black, which the page draws.
KEY_COLOR = 0x010101

_MSO_TRUE, _MSO_FALSE = -1, 0
_PP_SHOW_SPEAKER = 1
_PP_ADVANCE_MANUAL = 1
_PP_POINTER_ALWAYS_HIDDEN = 3
_PP_STATE_DONE = 5

# PowerPoint is busy (RPC_E_CALL_REJECTED / RPC_E_SERVERCALL_RETRYLATER).
_COM_BUSY = {-2147418111, -2147417846}
_COM_RETRIES = 20
_COM_RETRY_GAP_SEC = 0.1

# Wait before retrying a show that could not be reopened.
_REOPEN_RETRY_SEC = 2.0

_SHOW_WINDOW_CLASS = "screenClass"
_CHROME_PAGE_CLASS = "Chrome_RenderWidgetHostHWND"

_NEXT_KEYS = {"ArrowRight", "ArrowDown", "Space", "Enter", "PageDown"}
_PREV_KEYS = {"ArrowLeft", "ArrowUp", "PageUp"}


def _com(fn: Callable):
    """Run one COM call, waiting out a busy PowerPoint."""
    for attempt in range(_COM_RETRIES):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 — COMError, without importing comtypes here
            if getattr(exc, "hresult", None) not in _COM_BUSY or attempt == _COM_RETRIES - 1:
                raise
            time.sleep(_COM_RETRY_GAP_SEC)


def _new_application():
    import comtypes.client  # type: ignore

    # dynamic=True: late binding, so no generated wrapper modules on disk.
    return comtypes.client.CreateObject("PowerPoint.Application", dynamic=True)


class _Show:
    """One deck: its presentation, running show and last known position."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.presentation = None
        self.window = None  # SlideShowWindow
        self.view = None
        self.hwnd = 0
        self.first = 1  # first / last slide that is not hidden
        self.last = 1
        # (slide, animation click) to come back to if the show is closed.
        self.position: tuple[int, int] = (0, 0)
        self.failed = False


class PowerPointShows:
    """Every ``.pptx`` deck of the config, each in its own running show.

    All shows start at startup and stay running, so switching decks is
    only a change of window order.
    """

    def __init__(self, paths: Sequence[str]) -> None:
        self._shows = [_Show(p) for p in paths]
        self._app = None
        self._owns_app = False
        self._front = 0
        self._next_try = 0.0
        # Decks that could not be opened, one human-readable line each.
        self.problems: list[str] = []

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Open every deck. A deck that fails is recorded in ``problems``
        and left out; the others still run."""
        import comtypes  # type: ignore

        comtypes.CoInitialize()
        _use_physical_pixels()
        for show in self._shows:
            try:
                self._open(show)
                logger.info("PowerPoint slide show ready: %s", show.path)
            except Exception as exc:  # noqa: BLE001
                show.failed = True
                self.problems.append(f"{Path(show.path).name}: {exc}")
                logger.error("PowerPoint のスライドを開けません: %s", show.path, exc_info=True)

    def close(self) -> None:
        """End our shows. PowerPoint itself only quits when we started it
        and the operator has not opened anything in it since."""
        for show in self._shows:
            if show.presentation is not None:
                self._close_presentation(show)
        try:
            if self._app is not None and self._owns_app and self._app.Presentations.Count == 0:
                self._app.Quit()
        except Exception as exc:  # noqa: BLE001
            logger.debug("PowerPoint quit raised: %s", exc)
        self._app = None

    def _connect(self) -> None:
        self._app = _com(_new_application)
        # A PowerPoint that automation started is invisible until a window
        # opens; a visible one is the operator's and must survive us.
        self._owns_app = not self._app.Visible and self._app.Presentations.Count == 0

    def _open(self, show: _Show) -> None:
        if self._app is None:
            self._connect()
        if show.presentation is None:
            # Untitled = an in-memory copy: the file is never written or
            # locked, and one the operator has open for editing still works.
            show.presentation = _com(lambda: self._app.Presentations.Open(
                show.path, _MSO_TRUE, _MSO_TRUE, _MSO_FALSE))
        slides = show.presentation.Slides
        visible = [i for i in range(1, slides.Count + 1)
                   if not slides.Item(i).SlideShowTransition.Hidden]
        if not visible:
            raise ValueError("表示できるスライドがありません")
        show.first, show.last = visible[0], visible[-1]

        # Clicks fall through the cut-out page onto the show. A click meant
        # to bring the slides forward must not turn the page. (Disabling the
        # show window instead lets the click reach the app behind it.)
        for i in visible:
            slides.Item(i).SlideShowTransition.AdvanceOnClick = _MSO_FALSE

        settings = show.presentation.SlideShowSettings
        settings.ShowType = _PP_SHOW_SPEAKER
        # Pages turn only on our command, never on timings saved in the file.
        settings.AdvanceMode = _PP_ADVANCE_MANUAL
        settings.LoopUntilStopped = _MSO_FALSE
        # With a projector, presenter view would cover the operator console.
        settings.ShowPresenterView = _MSO_FALSE

        before = set(_find_windows(_SHOW_WINDOW_CLASS))
        show.window = _com(settings.Run)
        show.view = show.window.View
        new = [h for h in _find_windows(_SHOW_WINDOW_CLASS) if h not in before]
        if not new:
            raise RuntimeError("スライドショーのウィンドウが見つかりません")
        show.hwnd = new[0]
        show.view.PointerType = _PP_POINTER_ALWAYS_HIDDEN
        # The settings above count as edits. Closing the show (Alt+F4) would
        # then raise a "save changes?" dialog, and PowerPoint rejects every
        # command until somebody answers it.
        show.presentation.Saved = _MSO_TRUE
        if show.position == (0, 0):
            self._remember(show)

    def _close_presentation(self, show: _Show, log_level: int = logging.WARNING) -> None:
        try:
            show.presentation.Saved = _MSO_TRUE  # no "save changes?" prompt
            show.presentation.Close()
        except Exception as exc:  # noqa: BLE001
            logger.log(log_level, "PowerPoint のスライドを閉じられませんでした: %s", exc)
        show.presentation = show.window = show.view = None
        show.hwnd = 0

    def ensure_running(self) -> bool:
        """Reopen shows that were closed (Esc, or PowerPoint gone) at the
        position they were at. Returns True when something was reopened."""
        lost = [s for s in self._shows if not s.failed and not _is_window(s.hwnd)]
        if not lost or time.monotonic() < self._next_try:
            return False
        reopened = False
        for show in lost:
            logger.warning("PowerPoint のスライドショーが閉じられました。開き直します: %s", show.path)
            try:
                self._reopen(show)
                reopened = True
            except Exception as exc:  # noqa: BLE001
                logger.error("スライドショーを開き直せませんでした: %s", exc, exc_info=True)
                self._next_try = time.monotonic() + _REOPEN_RETRY_SEC
        if reopened:
            # The show opened last is the active one, whichever is on screen.
            self._activate(self._shows[self._front])
        return reopened

    def _reopen(self, show: _Show) -> None:
        try:
            self._app.Presentations.Count
        except Exception:  # noqa: BLE001
            # PowerPoint itself is gone, and every object we hold with it.
            self._app = None
            for s in self._shows:
                s.presentation = s.window = s.view = None
        if show.presentation is not None:
            # Usually gone already: closing its show closed it too.
            self._close_presentation(show, logging.DEBUG)
        self._open(show)
        slide, click = show.position
        if slide != show.first:
            _com(lambda: show.view.GotoSlide(slide, _MSO_TRUE))
        if click > 0:
            self._finish_transition(show)
            _com(lambda: show.view.GotoClick(click))
        logger.info("Restored %s to slide %d, click %d", show.path, slide, click)

    # ------------------------------------------------------------- commands
    def is_available(self, index: int) -> bool:
        return not self._shows[index].failed

    def bring_to_front(self, index: int) -> None:
        """Choose the deck directly below the audience window (see align)."""
        self._front = index
        self._activate(self._shows[index])

    def press(self, index: int, key: str) -> None:
        """Apply a Playwright key name as one step forward or back."""
        show = self._shows[index]
        if show.failed:
            logger.error("開けなかったスライドは操作できません: %s", show.path)
            return
        self._activate(show)
        if key in _NEXT_KEYS:
            self._next(show)
        elif key in _PREV_KEYS:
            self._finish_transition(show)
            _com(show.view.Previous)
        else:
            logger.warning("PowerPoint のスライドでは使えないキーです: %s", key)
            return
        self._remember(show)
        logger.info("PowerPoint %s → slide %d, click %d", key, *show.position)

    def reset(self, index: int) -> None:
        show = self._shows[index]
        if show.failed:
            return
        _com(lambda: show.view.GotoSlide(show.first, _MSO_TRUE))
        self._remember(show)

    def _next(self, show: _Show) -> None:
        self._finish_transition(show)
        before = self._read(show)
        if before[0] == show.last and before[1] >= _com(show.view.GetClickCount):
            # One step further is PowerPoint's black "end of slide show".
            logger.info("最後のスライドです。これ以上は送りません: %s", show.path)
            return
        _com(show.view.Next)
        if show.view.State == _PP_STATE_DONE:
            _com(show.view.Previous)
        elif self._read(show) == before:
            # A step sent while an animation still plays only completes
            # that animation; the page would lag one behind from then on.
            _com(show.view.Next)

    @staticmethod
    def _activate(show: _Show) -> None:
        # With several shows running, PowerPoint only draws animations in
        # the active one: elsewhere the click count advances but the screen
        # stays still (measured). This is PowerPoint's own notion of active;
        # it does not take the keyboard focus from the operator console.
        if not show.failed and _is_window(show.hwnd) and not show.window.Active:
            _com(show.window.Activate)

    @staticmethod
    def _finish_transition(show: _Show) -> None:
        # CurrentShowPosition is 0 while the slide transition plays, and a
        # step sent then only completes it (measured, PowerPoint 16).
        if _com(lambda: show.view.CurrentShowPosition) == 0:
            _com(show.view.Next)

    @staticmethod
    def _read(show: _Show) -> tuple[int, int]:
        slide = _com(lambda: show.view.Slide.SlideIndex)
        return slide, _com(show.view.GetClickIndex)

    def _remember(self, show: _Show) -> None:
        show.position = self._read(show)

    # ------------------------------------------------------------- layering
    def align(self, window: "SeeThroughWindow") -> None:
        """Keep the shows directly below the audience window, same area."""
        rect = window.page_rect()
        if rect is None:
            return
        order = [self._shows[self._front]]
        order += [s for s in self._shows if s is not order[0]]
        above = window.hwnd
        for show in order:
            if show.failed or not _is_window(show.hwnd):
                continue
            _place_below(show.hwnd, above, rect)
            above = show.hwnd


# ---------------------------------------------------------------- Win32 side
if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32")
    _ENUM_PROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    for _name, _args, _res in (
        ("EnumWindows", [_ENUM_PROC, wintypes.LPARAM], wintypes.BOOL),
        ("EnumChildWindows", [wintypes.HWND, _ENUM_PROC, wintypes.LPARAM], wintypes.BOOL),
        ("GetClassNameW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("GetWindowTextW", [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        ("IsWindow", [wintypes.HWND], wintypes.BOOL),
        ("IsIconic", [wintypes.HWND], wintypes.BOOL),
        ("GetWindow", [wintypes.HWND, wintypes.UINT], wintypes.HWND),
        ("GetWindowRect", [wintypes.HWND, ctypes.POINTER(wintypes.RECT)], wintypes.BOOL),
        ("SetWindowPos", [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4
         + [wintypes.UINT], wintypes.BOOL),
        ("GetWindowLongW", [wintypes.HWND, ctypes.c_int], wintypes.LONG),
        ("SetWindowLongW", [wintypes.HWND, ctypes.c_int, wintypes.LONG], wintypes.LONG),
        ("SetLayeredWindowAttributes",
         [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD], wintypes.BOOL),
        ("SetThreadDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_void_p),
    ):
        _fn = getattr(_user32, _name)
        _fn.argtypes, _fn.restype = _args, _res

_GWL_EXSTYLE = -20
_WS_EX_LAYERED = 0x80000
_LWA_COLORKEY, _LWA_ALPHA = 1, 2
_GW_HWNDNEXT = 2
_SWP_NOACTIVATE = 0x10
_SWP_ASYNCWINDOWPOS = 0x4000  # never block on a busy PowerPoint


def _use_physical_pixels() -> None:
    # This thread only (Tk keeps its own setting): with display scaling the
    # two windows would otherwise be measured in different units.
    _user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2


def _is_window(hwnd: int) -> bool:
    return bool(hwnd) and bool(_user32.IsWindow(hwnd))


def _find_windows(class_name: str, *, title: Optional[str] = None, parent: int = 0) -> list[int]:
    found: list[int] = []
    buf = ctypes.create_unicode_buffer(256)

    def visit(hwnd, _):
        _user32.GetClassNameW(hwnd, buf, 256)
        if buf.value.startswith(class_name):
            _user32.GetWindowTextW(hwnd, buf, 256)
            if title is None or title in buf.value:
                found.append(hwnd)
        return True

    if parent:
        _user32.EnumChildWindows(parent, _ENUM_PROC(visit), 0)
    else:
        _user32.EnumWindows(_ENUM_PROC(visit), 0)
    return found


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _place_below(hwnd: int, above: int, rect: tuple[int, int, int, int]) -> None:
    if _window_rect(hwnd) == rect and _user32.GetWindow(above, _GW_HWNDNEXT) == hwnd:
        return
    left, top, right, bottom = rect
    _user32.SetWindowPos(hwnd, above, left, top, right - left, bottom - top,
                         _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS)


class SeeThroughWindow:
    """The Chromium audience window, with its key-coloured pixels cut out.

    Chromium must run with ``--disable-direct-composition``: with it on,
    the window ignores the colour key and stays opaque (measured).
    """

    def __init__(self, title: str) -> None:
        """``title``: a page title unique to this window."""
        windows = _find_windows("Chrome_WidgetWin", title=title)
        if not windows:
            raise RuntimeError("聴衆画面のウィンドウが見つかりません")
        self.hwnd = windows[0]
        self._see_through: Optional[bool] = None
        style = _user32.GetWindowLongW(self.hwnd, _GWL_EXSTYLE)
        _user32.SetWindowLongW(self.hwnd, _GWL_EXSTYLE, style | _WS_EX_LAYERED)
        self.set_see_through(False)

    def set_see_through(self, on: bool) -> None:
        """Off while the page shows a Google deck or a video: a pixel that
        happens to have the key colour must not become a hole there."""
        if on == self._see_through:
            return
        _user32.SetLayeredWindowAttributes(
            self.hwnd, KEY_COLOR, 255, _LWA_COLORKEY if on else _LWA_ALPHA)
        self._see_through = on

    def page_rect(self) -> Optional[tuple[int, int, int, int]]:
        """The page area on screen (without title bar), None if minimized."""
        if not _is_window(self.hwnd) or _user32.IsIconic(self.hwnd):
            return None
        pages = _find_windows(_CHROME_PAGE_CLASS, parent=self.hwnd)
        return _window_rect(pages[0] if pages else self.hwnd)
