"""Screen capture + template matching (no GUI, no mouse control).

Kept separate from the GUI so it can be tested on its own.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

import cv2
import numpy as np


@dataclass
class Match:
    x: int            # centre of the match, in screenshot pixels
    y: int
    confidence: float
    scale: float
    w: int
    h: int


def to_gray(img: np.ndarray) -> np.ndarray:
    """Accept BGR, BGRA or gray images and return single-channel gray."""
    if img.ndim == 2:
        return img
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


def find_template(
    screen: np.ndarray,
    template: np.ndarray,
    threshold: float = 0.8,
    scales: Sequence[float] = (1.0,),
    grayscale: bool = True,
) -> Optional[Match]:
    """Return the best match above `threshold`, or None.

    `scales` lets you match a button that is drawn slightly bigger or smaller
    than when you captured it (e.g. after browser zoom changes).
    """
    if grayscale:
        screen_p, templ_p = to_gray(screen), to_gray(template)
    else:
        screen_p = screen[:, :, :3] if screen.ndim == 3 else screen
        templ_p = template[:, :, :3] if template.ndim == 3 else template

    best: Optional[Match] = None
    sh, sw = screen_p.shape[:2]
    for s in scales:
        if s == 1.0:
            t = templ_p
        else:
            t = cv2.resize(templ_p, None, fx=s, fy=s,
                           interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
        th, tw = t.shape[:2]
        if th < 4 or tw < 4 or th > sh or tw > sw:
            continue
        res = cv2.matchTemplate(screen_p, t, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if not np.isfinite(max_val):
            continue
        if best is None or max_val > best.confidence:
            best = Match(max_loc[0] + tw // 2, max_loc[1] + th // 2,
                         float(max_val), s, tw, th)
    if best and best.confidence >= threshold:
        return best
    return None


def scale_list(enabled: bool, lo: float = 0.8, hi: float = 1.2, steps: int = 9) -> list[float]:
    if not enabled:
        return [1.0]
    vals = list(np.linspace(lo, hi, steps))
    vals.sort(key=lambda v: abs(v - 1.0))  # try 1.0 first
    return [round(float(v), 3) for v in vals]


class ScreenGrabber:
    """Thin wrapper around mss. Create it in the thread that uses it."""

    def __init__(self, monitor_index: int = 0):
        import mss
        self._sct = mss.mss()
        # 0 = all monitors combined, 1 = primary, 2.. = others
        self.monitor = self._sct.monitors[monitor_index]

    def grab(self) -> np.ndarray:
        shot = self._sct.grab(self.monitor)
        # Copy: some mss backends (e.g. XShm on Linux) reuse the same buffer on every grab.
        return np.array(shot, dtype=np.uint8, copy=True)  # BGRA

    @property
    def origin(self) -> tuple[int, int]:
        return self.monitor["left"], self.monitor["top"]

    def close(self):
        self._sct.close()
