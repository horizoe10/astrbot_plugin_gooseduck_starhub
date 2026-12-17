"""Render the card templates to JPEG or transparent PNG with a local headless browser.

Playwright drives the Edge or Chrome already installed on the machine, falling back to Playwright's own Chromium.
Everything a card shows is inlined as data URIs, so the page needs no network access.
"""

from __future__ import annotations

import asyncio
import base64
import io
import math
import random
import time
from pathlib import Path

import jinja2
from PIL import Image

from . import gamedata as gd
from .cards import COVERS, NOTICES

BROWSER_CHANNELS = ["msedge", "chrome", None]  # None: Playwright's bundled Chromium
CARD_WIDTH = 800
SKILL_COLORS = {
    "变形": "#d2acff", "打喷嚏": "#62ebc0", "调查": "#76ceff", "死亡警告": "#ffda69",
    "击杀": "#ff9899", "刺杀": "#ff85b8", "吃尸体": "#bef080", "吃掉": "#ffc28e",
    "自动报告": "#84e3ff", "被静音": "#b6bdff", "植入炸弹": "#ff9572",
    "传递炸弹": "#ffc06b", "破坏": "#ff92cf", "破坏解除": "#8aef99",
}


def skill_badge(label: str) -> tuple[str, str]:
    name = {"已调查": "调查", "变形了": "变形", "击杀了": "击杀", "吃掉了": "吃掉",
            "使用了秘密实验室重生舱": "重生舱复活", "猜对了 {role}": "猜对身份",
            "猜错了 {role}": "猜错身份"}.get(label, label)
    hue = sum(i * ord(c) for i, c in enumerate(name, 1)) % 360
    return name, SKILL_COLORS.get(name, f"hsl({hue} 88% 78%)")


PIXEL_RATIO = 2
JPEG_QUALITY = 88
RENDER_TIMEOUT_MS = 30_000
KEEP_RENDERS_SECONDS = 3600
UI_ICONS = {"voted": "icon-voted", "skipped": "icon-skipped", "reported": "icon-reported", "trophy": "icon-trophy",
            "star": "icon-star", "silenced": "icon-silenced"}


def _data_uri(data: bytes, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def _dust(seed, count, height):
    rng = random.Random(seed)
    return ", ".join(
        f"{rng.randrange(800)}px {rng.randrange(height)}px {rng.randrange(3)}px "
        f"{rng.choice([0, 0, .5, 1])}px rgb(var(--dust) / {rng.uniform(.14, .82):.2f})"
        for _ in range(count)
    )


def _stroke(radius, color, points):
    return ", ".join(
        f"{radius*math.cos(math.tau*i/points):.3f}em {radius*math.sin(math.tau*i/points):.3f}em 0 {color}"
        for i in range(points)
    )


def screenshot_options(name: str, quality: int = JPEG_QUALITY) -> dict:
    if name in NOTICES:
        return {"full_page": True, "type": "png", "omit_background": True}
    return {"full_page": True, "type": "jpeg", "quality": quality}


class CardRenderer:
    def __init__(self, plugin_dir: Path, icon_cache_dir: Path, out_dir: Path):
        self.assets = plugin_dir / "assets"
        self.icon_dirs = [self.assets / "roles", icon_cache_dir]
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.env = jinja2.Environment(loader=jinja2.FileSystemLoader(plugin_dir / "templates"), autoescape=True,
                                      trim_blocks=True, lstrip_blocks=True)
        self.env.globals.update(logo=self._file_uri(plugin_dir / "logo.png"), dust=_dust, stroke=_stroke)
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
            if stem == "Nunito":
                weight = "200 1000"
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
        if template == "match_fusion":
            context["v"] = context["view"]
            context["skill_badge"] = skill_badge
        elif template == "daily_viz":
            context["d"] = context["daily"]
        return self.env.get_template(f"{template}.html").render(fonts_css=self.fonts_css, **context)

    def command_context(self, kind, **values):
        if kind in COVERS:
            title, art, command = COVERS[kind]
            if kind == "stats":
                command += " " + values["accounts"][0]["alias"]
            values.update(title=title, art=art, command_text=command)
        else:
            label, title, art, focus, color = NOTICES[kind]
            values.update(key=kind, label=label, title=title, art=art, focus=focus, color=color)
        posters = {art: self._file_uri(self.assets / "ui/investigation.png") if art == "investigation"
                   else self.poster(art, 1600)}
        roles = {1, 2, 3, 20, 29, 61}
        if kind == "help":
            posters[13] = self.poster(13, 1000)
        if kind == "stats":
            for match in values["stats"]["recent"]:
                posters[match["map_id"]] = self.poster(match["map_id"], 240)
                roles.add(match["role_id"])
        return dict(kind=kind, posters=posters, icons=self.icons(roles), ui=self.ui, **values)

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
            page = await browser.new_page(viewport={"width": CARD_WIDTH, "height": 100}, device_scale_factor=PIXEL_RATIO)
            try:
                page.set_default_timeout(RENDER_TIMEOUT_MS)
                await page.set_content(html, wait_until="load")
                await page.evaluate("document.fonts.ready")
                options = screenshot_options(name)
                extension = "png" if options["type"] == "png" else "jpg"
                out = self.out_dir / f"{name}-{int(time.time() * 1000)}.{extension}"
                await page.screenshot(path=str(out), **options)
            finally:
                await page.close()
        for pattern in ("*.jpg", "*.png"):
            for old in self.out_dir.glob(pattern):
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

