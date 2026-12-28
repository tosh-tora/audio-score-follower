#!/usr/bin/env python3
"""
core/slide_text.py - What the audience slide says, as text for the operator.

Pure functions (no Tk) that turn the config's texts into the console's
「表示中 / 次」 card. A deck opens on its title slide, which no trigger
describes: trigger N shows slide N+1. The title slide's text therefore
comes from the movement's own ``title_note``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, Tuple


def opening_slide(movement: Dict) -> str:
    """Text of the first thing a movement shows once it is loaded."""
    if movement.get("video"):
        return f"🎬 動画 {Path(movement['video']).name}"
    title = (movement.get("title_note") or "").strip()
    return title or f"{movement.get('id')}楽章 1枚目（title_note 未設定）"


def _trigger_text(trigger: Dict) -> str:
    # note / author are not validated by ConfigLoader: any JSON value.
    note = str(trigger.get("note") or "").strip()
    author = str(trigger.get("author") or "").strip()
    text = note or f"{trigger['measure']} 小節目（note なし）"
    return f"{text}\nby {author}" if author else text


def _one_line(text: str) -> str:
    """Notes are broken for the projector; re-flow them for the card."""
    return " ".join(text.split())


def slide_preview(snapshot: Dict) -> Tuple[Tuple[str, str], Tuple[str, str]]:
    """((heading, text) on screen now, (heading, text) coming next).

    ``snapshot`` is ``AppState.get_all()``. Goes by the triggers that
    FIRED, not by the current measure: during the cooldown, or after a
    manual →, the measure count and the slide on screen differ.
    """
    triggers = sorted(snapshot["triggers"], key=lambda t: int(t["measure"]))
    fired = snapshot["last_fired_measure"]
    shown = [t for t in triggers if fired is not None and int(t["measure"]) <= fired]
    pending = triggers[len(shown):]

    if shown:
        current = (f"表示中（{shown[-1]['measure']} 小節目）", _trigger_text(shown[-1]))
    else:
        heading = "表示中" if snapshot["playback"] else "表示中（1枚目）"
        current = (heading, snapshot["opening_slide"] or "--")

    if pending:
        following = (f"次（{pending[0]['measure']} 小節目）", _trigger_text(pending[0]))
    elif snapshot["next_opening_slide"]:
        following = (
            f"次の曲（{snapshot['movement_number'] + 1}曲目）",
            snapshot["next_opening_slide"],
        )
    else:
        following = ("次", "なし（最後のスライド）")
    return (current[0], _one_line(current[1])), (following[0], _one_line(following[1]))


def fit_text(
    text: str, measure: Callable[[str], int], width: int, max_lines: int
) -> str:
    """Wrap ``text`` to ``width`` px and end it with 「…」 past ``max_lines``.

    Breaks between any two characters: Tk's own word wrap only breaks at
    spaces when a line has one, which leaves Japanese lines half empty.
    ``measure`` is ``tkinter.font.Font.measure``.
    """
    lines = [""]
    for ch in text:
        if lines[-1] and measure(lines[-1] + ch) > width:
            if len(lines) >= max_lines:
                last = lines[-1]
                while last and measure(last + "…") > width:
                    last = last[:-1]
                lines[-1] = last + "…"
                break
            lines.append("")
            if ch == " ":
                continue
        lines[-1] += ch
    return "\n".join(lines)
