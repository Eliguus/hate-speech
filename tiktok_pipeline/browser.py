"""Chrome session (Playwright) that records the JSON TikTok's own site loads.

TikTok's web API only answers signed requests. Instead of signing them ourselves,
we open TikTok pages in a real browser and keep the API responses it receives
(``scroll_capture``). Comments are simpler: their endpoint answers plain
``fetch()`` calls made from inside a tiktok.com page (``fetch_json``).
"""

from __future__ import annotations

import json
import logging
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

log = logging.getLogger(__name__)

CAPTCHA_SELECTOR = "[id*='captcha-verify'], [class*='captcha-verify'], #captcha_container"
FETCH_JS = """async (url) => {
    const r = await fetch(url, {credentials: 'include'});
    return [r.status, await r.text()];
}"""


# session facts TikTok reports in its page data; identifiers (wid, odinId ...) are left out
CONTEXT_FIELDS = ("region", "language", "clusterRegion", "botType", "appType", "host")


@dataclass
class Capture:
    """What one feed page (search / hashtag / profile) returned."""
    items: list[dict] = field(default_factory=list)
    metas: list[dict] = field(default_factory=list)   # each response minus its items
    side: dict[str, dict] = field(default_factory=dict)
    has_more: bool = True
    notice: str = ""
    empty_responses: int = 0


class CaptchaError(RuntimeError):
    """TikTok showed a captcha that can't be solved in headless mode."""


def load_cookies_txt(path: str | Path) -> list[dict[str, Any]]:
    """Netscape cookies.txt -> Playwright cookies."""
    cookies = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.removeprefix("#HttpOnly_")
        parts = line.split("\t")
        if line.startswith("#") or len(parts) < 7:
            continue
        domain, _, cpath, secure, _, name, value = parts[:7]
        cookies.append({"name": name, "value": value, "domain": domain,
                        "path": cpath or "/", "secure": secure == "TRUE"})
    return cookies


def _skip_media(route) -> None:
    """Don't download videos, images or fonts; only the JSON matters."""
    if route.request.resource_type in ("media", "image", "font"):
        route.abort()
    else:
        route.continue_()


class TikTokBrowser:
    """One browser session for a whole run. Use as a context manager.

    session_file: Playwright storage state saved by ``scrape.py login`` (optional).
    cookies_file: Netscape cookies.txt with a TikTok login (optional).
    delay:        random (min, max) seconds between page loads.
    """

    def __init__(self, *, headless: bool = True, session_file: str | Path | None = None,
                 cookies_file: str | Path | None = None,
                 delay: tuple[float, float] = (3.0, 6.0)) -> None:
        self.headless = headless
        self.session_file = session_file
        self.cookies_file = cookies_file
        self.delay = delay
        self._last_nav = 0.0

    def __enter__(self) -> "TikTokBrowser":
        self._pw = sync_playwright().start()
        args = {"headless": self.headless,
                "args": ["--disable-blink-features=AutomationControlled"]}
        try:
            self.browser = self._pw.chromium.launch(channel="chrome", **args)
        except PlaywrightError:
            log.warning("Google Chrome not found; using Playwright's Chromium")
            self.browser = self._pw.chromium.launch(**args)

        # Headless Chrome says "HeadlessChrome" in its user agent, which TikTok blocks.
        major = self.browser.version.split(".")[0]
        self.context = self.browser.new_context(
            user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"),
            viewport={"width": 1280, "height": 860},
            locale="en-US",
            storage_state=self.session_file,
        )
        if self.cookies_file:
            self.context.add_cookies(load_cookies_txt(self.cookies_file))
        self.context.route("**/*", _skip_media)
        self.page = self.context.new_page()
        return self

    def __exit__(self, *exc) -> None:
        self.browser.close()
        self._pw.stop()

    def is_logged_in(self) -> bool:
        return any(c["name"] == "sessionid" and c["value"] for c in self.context.cookies())

    # ------------------------------------------------------------------ navigation
    def goto(self, url: str) -> None:
        """Open a page politely, retrying in a fresh tab when TikTok stalls."""
        wait = random.uniform(*self.delay) - (time.time() - self._last_nav)
        time.sleep(max(wait, 0))
        self._last_nav = time.time()
        for attempt in (1, 2, 3):
            try:
                self.page.goto(url, timeout=45_000, wait_until="commit")
                break
            except PlaywrightError as exc:
                if attempt == 3:
                    raise
                log.warning("Loading %s failed (%s); retrying", url, str(exc).splitlines()[0])
                stuck, self.page = self.page, self.context.new_page()
                stuck.close()
                time.sleep(10 * attempt)
        try:  # TikTok pages can take ages to "finish"; the data arrives well before
            self.page.wait_for_load_state("domcontentloaded", timeout=20_000)
        except PlaywrightTimeout:
            pass
        self.page.wait_for_timeout(1500)
        self.check_captcha()

    def check_captcha(self) -> None:
        try:
            box = self.page.locator(CAPTCHA_SELECTOR).first
            visible = box.count() > 0 and box.is_visible()
        except PlaywrightError:
            visible = False
        if not visible:
            return
        if self.headless:
            raise CaptchaError("TikTok showed a captcha. Re-run with --visible and solve it; "
                               "finished work is kept.")
        log.warning("Captcha: solve it in the browser window (waiting up to 5 minutes)")
        self.page.locator(CAPTCHA_SELECTOR).first.wait_for(state="hidden", timeout=300_000)

    # ------------------------------------------------------------------ data
    def fetch_json(self, path: str) -> dict[str, Any] | None:
        """GET a TikTok API path from inside the page; retries empty answers."""
        if not self.page.url.startswith("https://www.tiktok.com"):
            self.goto("https://www.tiktok.com/explore")
        for attempt in (1, 2, 3):
            try:
                status, text = self.page.evaluate(FETCH_JS, path)
                if status == 200 and text.strip():
                    return json.loads(text)
            except (PlaywrightError, json.JSONDecodeError) as exc:
                log.debug("fetch %s failed: %s", path, exc)
            time.sleep(2 ** attempt)
        return None

    def scroll_capture(self, url: str, endpoint: str,
                       extract: Callable[[dict], Iterable[dict]], max_items: int,
                       side_endpoints: tuple[str, ...] = (), idle_limit: int = 8) -> Capture:
        """Open ``url``, scroll, and collect items from ``endpoint`` responses.

        Stops at ``max_items``, when TikTok says there is no more, or after
        ``idle_limit`` scrolls without new items. Reloads once if nothing arrives.
        Also keeps each response's metadata (everything but the items) and the
        first response of each of ``side_endpoints`` (e.g. a hashtag's details).
        """
        pending: list[tuple[str, dict]] = []
        cap = Capture()

        def on_response(resp) -> None:
            path = urlsplit(resp.url).path
            if path == endpoint or path in side_endpoints:
                try:
                    pending.append((path, resp.json()))
                except Exception:  # empty body = TikTok refused this page
                    cap.empty_responses += 1

        items: dict[str, dict] = {}
        self.context.on("response", on_response)
        try:
            for attempt in (1, 2):
                self.goto(url)
                idle, has_more = 0, True
                while len(items) < max_items and idle < idle_limit and has_more:
                    self.page.wait_for_timeout(random.randint(1800, 3200))
                    before = len(items)
                    while pending:
                        path, payload = pending.pop(0)
                        if path != endpoint:
                            cap.side.setdefault(path, payload)
                            continue
                        cap.metas.append({k: v for k, v in payload.items()
                                          if k not in ("itemList", "item_list", "data")})
                        for item in extract(payload):
                            items.setdefault(str(item.get("id")), item)
                        has_more = bool(payload.get("hasMore", payload.get("has_more", 1)))
                    if len(items) > before:
                        idle = 0
                        log.info("  %d videos", len(items))
                    else:
                        idle += 1
                        self.check_captcha()
                    # wheel events scroll whatever is under the mouse: keep it on the feed
                    self.page.mouse.move(random.randint(560, 760), random.randint(420, 620))
                    self.page.mouse.wheel(0, random.randint(2200, 3200))
                cap.has_more = has_more
                if items:
                    break
                if attempt == 1:
                    log.info("Nothing loaded from %s; reloading once", url)
            cap.notice = self.visible_text()
        finally:
            self.context.remove_listener("response", on_response)
        cap.items = list(items.values())[:max_items]
        return cap

    def visible_text(self, limit: int = 600) -> str:
        """Start of the page's visible text (where TikTok shows notices/warnings)."""
        try:
            main = self.page.locator("main")
            box = main.first if main.count() else self.page.locator("body")
            return " | ".join(line.strip() for line in box.inner_text(timeout=5000).splitlines()
                              if line.strip())[:limit]
        except PlaywrightError:
            return ""

    def screenshot(self, path: str | Path) -> str | None:
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(path))
            return str(path)
        except PlaywrightError:
            return None

    def tiktok_context(self) -> dict:
        """What TikTok reports about this session (region, language ...), no identifiers."""
        if not self.page.url.startswith("https://www.tiktok.com"):
            self.goto("https://www.tiktok.com/explore")
        ctx = (self.page_data() or {}).get("__DEFAULT_SCOPE__", {}).get("webapp.app-context", {})
        return {k: ctx.get(k) for k in CONTEXT_FIELDS if k in ctx}

    def page_data(self) -> dict | None:
        """The JSON TikTok embeds in the current page (used for single videos)."""
        sel = "script#__UNIVERSAL_DATA_FOR_REHYDRATION__"
        try:
            self.page.wait_for_selector(sel, state="attached", timeout=20_000)
            return json.loads(self.page.locator(sel).text_content() or "null")
        except (PlaywrightError, json.JSONDecodeError):
            return None
