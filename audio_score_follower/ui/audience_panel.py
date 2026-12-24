#!/usr/bin/env python3
"""
audience_panel.py - Pure logic behind the audience-facing screen (Issue #8)

The audience sees one Chromium window: the Google Slides deck (iframe
``/embed``) on the left and a tracking panel on the right, rendered by
``ui/audience/host.html``. Everything that decides WHAT the panel shows
lives here so it can be tested headless; the page only draws the view
dict it is handed (``window.asfUpdate``).

``resolve_status()`` is the SINGLE SOURCE OF TRUTH for the tracking
status both screens show (Issue #51). The operator console used to grade
itself — it said 「追随中」 while the audience screen next to it already
said 「見失い中」, which is exactly the moment the operator has to decide
whether to intervene. ``ui/gui_tkinter.py`` now calls this and only adds
operator-facing detail (慣性の残り秒数, 復帰キー) in parentheses.

No Tk / Playwright dependencies (the thresholds import from ui.common
only pulls in the stdlib tkinter module, no display needed).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from audio_score_follower.config.loader import is_powerpoint_path, is_video_movement
from audio_score_follower.ui.common import confidence_level

HOST_HTML = Path(__file__).parent / "audience" / "host.html"

# The confidence that grades the status is sampled once per second: the
# per-frame value would flip the status word (and Berlioz's face) faster
# than an audience can read.
CONFIDENCE_REFRESH_SEC = 1.0
# Issue #8: 「人が調整！」 stays up for about a second after a correction.
MANUAL_FLASH_SEC = 1.0
# How long the confidence has to stay in the red band before the panel
# calls it 見失い中. Short dips happen in quiet passages; see
# docs/calibration.md 「追随状態の表示」.
LOST_CONFIDENCE_SEC = 3.0


@dataclass(frozen=True)
class PanelView:
    # The panel shows only Berlioz's face and the status word under it.
    # Movement / measure / beat / confidence numbers were dropped: the
    # audience reads the slides, and the face already says how it goes.
    status: str
    status_level: str  # "tracking" | "checking" | "acquiring" | "lost" | "waiting"
    manual: bool
    # Not sent to the page: the sampled confidence band that grades the
    # status ("good" | "mid" | "low" | "none"), when it was sampled, and
    # since when it has been in the red band (None = it is not).
    confidence_level: str = "none"
    confidence_sampled_at: float = 0.0
    low_since: Optional[float] = None

    def to_js(self) -> dict:
        return {"status": self.status, "status_level": self.status_level,
                "manual": self.manual}


def resolve_status(
    state: dict,
    *,
    conf_level: str,
    now: float,
    low_since: Optional[float] = None,
) -> tuple[str, str, Optional[float]]:
    """Decide the tracking status shown on the audience panel AND the
    operator console.

    Args:
        state: an ``AppState.get_all()`` snapshot.
        conf_level: "good" / "mid" / "low" from
            ``ui.common.confidence_level``, or "none" while idle.
        now: ``time.monotonic()``.
        low_since: the caller's previous ``low_since`` (the monotonic
            time confidence entered the red band), or None.

    Returns ``(label, level, low_since)``. ``level`` is one of
    waiting / acquiring / tracking / checking / lost — the caller maps it
    to its own palette; the LABELS are deliberately identical on both
    screens so the operator never reads a rosier word than the audience.

    While tracking, the confidence itself grades the status, so neither
    screen shows 「追随中」 next to a red number. The red band has to
    persist (LOST_CONFIDENCE_SEC) before we admit to 見失い中 — short dips
    happen in quiet passages (docs/calibration.md 「追随状態の表示」).
    """
    if state.get("performance_ended") or state.get("waiting_for_start"):
        return "待機中", "waiting", None
    if not state.get("is_locked_in"):
        return "曲を捕捉中", "acquiring", None
    if state.get("is_in_inertia") or state.get("is_mismatched"):
        return "見失い中", "lost", None
    if conf_level == "mid":
        return "確認中", "checking", None
    if conf_level == "low":
        since = low_since if low_since is not None else now
        if now - since >= LOST_CONFIDENCE_SEC:
            return "見失い中", "lost", since
        return "確認中", "checking", since
    return "追随中", "tracking", None


def build_panel_view(
    state: dict, now: float, last: Optional[PanelView] = None
) -> PanelView:
    """Map an AppState snapshot (``get_all()``) to what the panel shows.

    ``now`` is time.monotonic() (the clock ``manual_adjust_at`` uses).
    ``last`` is the previously built view; it carries the confidence
    sample so the status is regraded only every CONFIDENCE_REFRESH_SEC.
    """
    idle = bool(state.get("performance_ended") or state.get("waiting_for_start"))

    if idle:
        conf_level, sampled_at = "none", now
    elif (
        last is not None
        and last.confidence_level != "none"
        and now - last.confidence_sampled_at < CONFIDENCE_REFRESH_SEC
    ):
        conf_level, sampled_at = last.confidence_level, last.confidence_sampled_at
    else:
        conf = float(state.get("display_confidence", state.get("confidence", 0.0)))
        conf_level, sampled_at = confidence_level(conf), now

    # The status is graded off the SAMPLED confidence level, not the live
    # one, so it changes at most once per CONFIDENCE_REFRESH_SEC.
    status, status_level, low_since = resolve_status(
        state,
        conf_level=conf_level,
        now=now,
        low_since=last.low_since if last is not None else None,
    )

    adjusted_at = state.get("manual_adjust_at")
    manual = adjusted_at is not None and 0.0 <= now - adjusted_at < MANUAL_FLASH_SEC

    return PanelView(
        status=status,
        status_level=status_level,
        manual=manual,
        confidence_level=conf_level,
        confidence_sampled_at=sampled_at,
        low_since=low_since,
    )


def pick_presentation_screen(screens: list[dict]) -> Optional[dict]:
    """Choose the projector screen from ``getScreenDetails()`` entries.

    The laptop panel shows the operator console, so the slides go to a
    screen that is not built in. Preference: external and non-primary
    (desktop with two monitors), then external (laptop whose projector
    was made primary), then non-primary. None when only the operator's
    screen exists — the caller then does NOT go fullscreen, or
    rehearsing on a bare laptop would bury the console.
    """
    if len(screens) < 2:
        return None
    external = [s for s in screens if s.get("isInternal") is False]
    secondary = [s for s in screens if not s.get("isPrimary", False)]
    for candidates in (
        [s for s in external if s in secondary],
        external,
        secondary,
    ):
        if candidates:
            return candidates[0]
    return None


_DECK_ID_RE = re.compile(r"docs\.google\.com/presentation/d/(e/)?([A-Za-z0-9_-]+)")


def to_embed_url(slide_url: str) -> str:
    """Turn any Google Slides URL of a deck into its embeddable viewer URL.

    ``/present`` (and ``/edit``) refuse to be framed (X-Frame-Options:
    sameorigin), so the host page must iframe ``/embed``. ``rm=minimal``
    hides the viewer's control bar; ``start=false`` disables autoplay.
    Raises ValueError for URLs that are not a Slides deck.
    """
    m = _DECK_ID_RE.search(slide_url or "")
    if not m:
        raise ValueError(
            f"Google Slides の URL または .pptx ファイルとして解釈できません: {slide_url!r}")
    published, deck_id = m.groups()
    prefix = "e/" if published else ""
    return (
        f"https://docs.google.com/presentation/d/{prefix}{deck_id}"
        "/embed?rm=minimal&start=false&loop=false"
    )


def _normalize_deck(deck: str) -> str:
    if not is_powerpoint_path(deck):
        return to_embed_url(deck)
    path = Path(deck.strip()).resolve()
    if not path.is_file():
        raise ValueError(f"PowerPoint ファイルが見つかりません: {path}")
    return str(path)


def resolve_decks(
    movements: list[dict], default_url: Optional[str]
) -> tuple[list[str], list[Optional[int]]]:
    """Decide which deck each movement shows.

    Returns ``(decks, index)``: the distinct decks to preload (embed URLs, or
    absolute paths of PowerPoint files), in first-use order, and per movement the position of its deck in
    ``decks`` (None for a video movement, or a slides movement with
    neither its own ``slide_url`` nor a default — the dry-run case).

    Movements naming the same deck (in any URL form) share one entry, so
    the deck keeps its page across them, as with a single-deck config.
    Raises ValueError naming the movement whose URL is not a Slides deck or
    whose PowerPoint file does not exist.
    """
    decks: list[str] = []
    index: list[Optional[int]] = []
    for i, movement in enumerate(movements):
        url = movement.get("slide_url") or default_url
        if is_video_movement(movement) or not url:
            index.append(None)
            continue
        try:
            deck = _normalize_deck(url)
        except ValueError as exc:
            where = f"movements[{i}].slide_url" if movement.get("slide_url") else "--slide-url"
            raise ValueError(f"{where}: {exc}") from exc
        if deck not in decks:
            decks.append(deck)
        index.append(decks.index(deck))
    return decks, index
