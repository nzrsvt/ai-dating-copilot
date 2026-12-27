"""Mouse and keyboard at a human pace: easy to follow on screen and gentle on the site."""

import asyncio
import math
import random

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page

_CURSOR = """() => {
  if (document.getElementById("copilot-cursor")) return;
  const dot = document.createElement("div");
  dot.id = "copilot-cursor";
  Object.assign(dot.style, {
    position: "fixed", left: "-40px", top: "-40px", width: "22px", height: "22px",
    margin: "-11px", borderRadius: "50%", background: "#2B59FF66",
    border: "2px solid #2B59FF", zIndex: 99999, pointerEvents: "none",
  });
  document.documentElement.append(dot);
  addEventListener("mousemove", e => {
    Object.assign(dot.style, {left: e.clientX + "px", top: e.clientY + "px"});
  }, true);
}"""


class Human:
    """`speed` 1 is a relaxed person, larger is faster, 0 removes every pause."""

    def __init__(self, page: Page, speed: float = 1.0, seed: int | None = None) -> None:
        self._page = page
        self._speed = speed
        self._random = random.Random(seed)
        self._at = (200.0, 200.0)

    async def pause(self, low: float, high: float) -> None:
        if self._speed:
            await asyncio.sleep(self._random.uniform(low, high) / self._speed)

    async def read(self, text: str) -> None:
        """Take the time a person needs to read this."""
        seconds = min(1 + len(text) / 30, 6)
        await self.pause(seconds * 0.8, seconds * 1.2)

    async def click(self, target: Locator) -> None:
        if not self._speed:
            await target.click()
            return
        try:
            await target.scroll_into_view_if_needed()
            box = await target.bounding_box()
        except PlaywrightError:  # the page redrew the element while we were looking at it
            box = None
        if box is None:
            await target.click()
            return
        await self._move(
            box["x"] + box["width"] * self._random.uniform(0.35, 0.65),
            box["y"] + box["height"] * self._random.uniform(0.35, 0.65),
        )
        await self.pause(0.08, 0.2)
        # The page may have redrawn meanwhile, so let Playwright find the element again.
        await target.click()

    async def type(self, target: Locator, text: str) -> None:
        await self.click(target)
        await target.fill("")
        if not self._speed:
            await target.fill(text)
            return
        for character in text:
            await self._page.keyboard.type(character)
            await self.pause(0.08, 0.24)  # about six characters a second, a good typist
            if character in ".,!?":
                await self.pause(0.2, 0.5)

    async def _move(self, x: float, y: float) -> None:
        await self._page.evaluate(_CURSOR)
        x0, y0 = self._at
        distance = math.dist((x0, y0), (x, y))
        # A slight arc: the control point sits off the straight line.
        bend = self._random.uniform(-0.18, 0.18)
        cx, cy = (x0 + x) / 2 - (y - y0) * bend, (y0 + y) / 2 + (x - x0) * bend
        steps = max(6, int(distance / 14))
        for step in range(1, steps + 1):
            t = step / steps
            t = t * t * (3 - 2 * t)  # start and stop gently
            a, b, c = (1 - t) ** 2, 2 * t * (1 - t), t * t
            await self._page.mouse.move(a * x0 + b * cx + c * x, a * y0 + b * cy + c * y)
            await self.pause(0.007, 0.013)
        self._at = (x, y)
