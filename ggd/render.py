"""Render the card templates (templates/*.html) to JPEG images with a local headless browser.

Playwright drives the Edge or Chrome already installed on the machine, falling back to Playwright's own Chromium.
Everything a card shows is inlined as data URIs, so the page needs no network access.
"""

from __future__ import annotations

import asyncio
import base64
import io
import time
from pathlib import Path

import jinja2
from PIL import Image

from . import gamedata as gd

BROWSER_CHANNELS = ["msedge", "chrome", None]  # None: Playwright's bundled Chromium
CARD_WIDTH = 800
PIXEL_RATIO = 2
JPEG_QUALITY = 88
RENDER_TIMEOUT_MS = 30_000
KEEP_RENDERS_SECONDS = 3600
UI_ICONS = {"voted": "icon-voted", "skipped": "icon-skipped", "reported": "icon-reported", "trophy": "icon-trophy",
            "star": "icon-star", "silenced": "icon-silenced"}


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


class CardRenderer:
    def __init__(self, plugin_dir: Path, icon_cache_dir: Path, out_dir: Path):
        self.assets = plugin_dir / "assets"
        self.icon_dirs = [self.assets / "roles", icon_cache_dir]
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.env = jinja2.Environment(loader=jinja2.FileSystemLoader(plugin_dir / "templates"), autoescape=True)
        self.fonts_css = self._fonts_css()
        self.ui = {key: self._file_uri(self.assets / "ui" / f"{name}.png") for key, name in UI_ICONS.items()}
        self.ui["modes"] = {path.name: self._file_uri(path) for path in (self.assets / "ui").glob("mode-*.png")}
        self._icons: dict[int, str] = {}
        self._posters: dict[tuple[int, int], str] = {}
        self._playwright = None
        self._browser = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------ inlined assets
    @staticmethod
    def _file_uri(path: Path) -> str:
        return _data_uri(path.read_bytes(), "image/png") if path.exists() else ""

    def _fonts_css(self) -> str:
        """@font-face rules for assets/fonts/<Family>-<weight>.woff2, e.g. BarlowCondensed-600 -> 'Barlow Condensed'."""
        rules = []
        for path in sorted((self.assets / "fonts").glob("*.woff2")):
            stem, weight = path.stem.rsplit("-", 1)
            family = "".join(f" {c}" if c.isupper() and i else c for i, c in enumerate(stem))
            rules.append(f"@font-face{{font-family:'{family}';font-weight:{weight};font-display:block;"
                         f"src:url({_data_uri(path.read_bytes(), 'font/woff2')}) format('woff2');}}")
        return "\n".join(rules)

    def missing_icons(self, role_ids: set[int]) -> set[int]:
        return {r for r in role_ids if not any((d / f"{r}.png").exists() for d in self.icon_dirs)}

    def icons(self, role_ids: set[int]) -> dict[int, str]:
        """Role id -> data URI for the roles that have an icon; templates draw a lettered circle for the rest."""
        for role_id in role_ids - set(self._icons):
            path = next((d / f"{role_id}.png" for d in self.icon_dirs if (d / f"{role_id}.png").exists()), None)
            if path:
                self._icons[role_id] = self._file_uri(path)
        return {r: self._icons[r] for r in role_ids if r in self._icons}

    def poster(self, map_id: int | None, width: int) -> str:
        """The map's in-game splash art, scaled to the given width."""
        path = self.assets / "maps" / f"{map_id}.jpg"
        if map_id not in gd.MAP_SPLASH or not path.exists():
            return ""
        if (map_id, width) not in self._posters:
            with Image.open(path) as im:
                im.thumbnail((width, width))
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=82)
            self._posters[(map_id, width)] = _data_uri(buf.getvalue(), "image/jpeg")
        return self._posters[(map_id, width)]

    def html(self, template: str, **context) -> str:
        return self.env.get_template(f"{template}.html").render(fonts_css=self.fonts_css, **context)

    # ------------------------------------------------------------ browser
    async def _ensure_browser(self):
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        from playwright.async_api import async_playwright

        if self._playwright is None:
            self._playwright = await async_playwright().start()
        errors = []
        for channel in BROWSER_CHANNELS:
            try:
                self._browser = await self._playwright.chromium.launch(channel=channel) if channel else \
                    await self._playwright.chromium.launch()
                return self._browser
            except Exception as exc:
                errors.append(f"{channel or 'chromium'}: {str(exc).splitlines()[0]}")
        raise RuntimeError("找不到可用的浏览器（" + "；".join(errors) + "）")

    async def screenshot(self, html: str, name: str) -> Path:
        """The page as a full-height JPEG in out_dir. Renders one card at a time."""
        async with self._lock:
            browser = await self._ensure_browser()
            page = await browser.new_page(viewport={"width": CARD_WIDTH, "height": 600}, device_scale_factor=PIXEL_RATIO)
            try:
                page.set_default_timeout(RENDER_TIMEOUT_MS)
                await page.set_content(html, wait_until="load")
                await page.evaluate("document.fonts.ready")
                out = self.out_dir / f"{name}-{int(time.time() * 1000)}.jpg"
                await page.screenshot(path=str(out), full_page=True, type="jpeg", quality=JPEG_QUALITY)
            finally:
                await page.close()
        for old in self.out_dir.glob("*.jpg"):
            if time.time() - old.stat().st_mtime > KEEP_RENDERS_SECONDS:
                old.unlink(missing_ok=True)
        return out

    async def close(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None

