"""鹅鸭星枢 (Goose Duck Starhub)：解析 gaggle.fun 官方鹅鸭杀对局，绑定账号后自动推送新对局和每日日报。"""

from __future__ import annotations

import asyncio
import io
import re
import secrets
import shutil
import sys
import time
from types import SimpleNamespace
from pathlib import Path

from PIL import Image

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools

from .ggd import gamedata as gd
from .ggd.cards import stats_data
from .ggd.daily import build_daily, daily_text, match_records
from .ggd.gaggle import GaggleClient, GaggleError, LoginExpired, find_match_ids
from .ggd.match import match_text, parse_match, stats_text
from .ggd.render import CardRenderer, screenshot_options
from .ggd.store import SEEN_LIMIT, Store

PLUGIN_NAME = "astrbot_plugin_gooseduck_starhub"
LEGACY_PLUGIN_NAME = "astrbot_plugin_ggd_stats"  # the plugin's name before it became 鹅鸭星枢
COMMAND_WORDS = {"鹅鸭杀", "ggd"}
# sub-command word -> handler, for "/鹅鸭杀 …" messages that AstrBot's own matching misses (see on_message)
SUBCOMMANDS = {
    "帮助": "ggd_help", "help": "ggd_help",
    "对局": "ggd_match", "查询": "ggd_match", "match": "ggd_match",
    "战绩": "ggd_stats", "最近": "ggd_stats", "stats": "ggd_stats",
    "日报": "ggd_daily", "daily": "ggd_daily",
    "登录": "ggd_login", "login": "ggd_login",
    "绑定": "ggd_bind", "token": "ggd_bind",
    "账号": "ggd_accounts", "accounts": "ggd_accounts", "订阅列表": "ggd_accounts",
    "订阅": "ggd_subscribe", "subscribe": "ggd_subscribe",
    "退订": "ggd_unsubscribe", "unsubscribe": "ggd_unsubscribe", "取消订阅": "ggd_unsubscribe",
    "解绑": "ggd_unbind", "unbind": "ggd_unbind",
}
RECENT_COUNT = 10
MATCH_CACHE_SIZE = 50
FLUSH_PER_MESSAGE = 3
ICON_SIZE = 192
DAY_MS = 24 * 3600 * 1000
DAILY_PREFIX = "daily:"  # queue key of a daily report: daily:<day start ms>
DAILY_LATE_MS = 12 * 3600 * 1000  # skip a daily report the bot was down for longer than this after its day ended

HELP = """🦢 鹅鸭星枢 · 鹅鸭杀战绩助手
/鹅鸭杀 对局 <链接或对局ID>：查看对局详情（直接发对局链接也会自动解析）
/鹅鸭杀 战绩 [账号]：总览和最近 10 场
/鹅鸭杀 对局 <序号>：查看战绩列表里的第几场
/鹅鸭杀 日报 [昨天|月-日]：本会话订阅账号的当日战绩日报
/鹅鸭杀 账号：已绑定账号和本会话的订阅
/鹅鸭杀 订阅 <账号…|全部>：在本会话推送这些账号的新对局
/鹅鸭杀 退订 <账号…|全部>
/鹅鸭杀 解绑 <账号>

绑定账号（请私聊机器人）：
/鹅鸭杀 登录 <邮箱> <密码> [备注名]：邮箱密码注册的 Gaggle 账号
/鹅鸭杀 绑定 <令牌> [备注名]：Google / Apple 登录的账号，发送 /鹅鸭杀 绑定 查看获取方法"""

TOKEN_GUIDE = """Google / Apple 登录的账号需要用登录令牌绑定：
1. 电脑浏览器打开 gaggle.fun 并登录
2. 按 F12 打开控制台（Console），粘贴下面这行回车
3. 把输出的长字符串发给我：/鹅鸭杀 绑定 <令牌> [备注名]

(async()=>{const k=Object.keys(localStorage).find(k=>k.startsWith('firebase:authUser'));if(k)return console.log(JSON.parse(localStorage[k]).stsTokenManager.refreshToken);const db=await new Promise(r=>indexedDB.open('firebaseLocalStorageDb').onsuccess=e=>r(e.target.result));const all=await new Promise(r=>db.transaction('firebaseLocalStorage').objectStore('firebaseLocalStorage').getAll().onsuccess=e=>r(e.target.result));console.log(all.find(x=>x.fbase_key.startsWith('firebase:authUser')).value.stsTokenManager.refreshToken)})()

令牌等同于登录状态，只发给机器人，不要发到群里。"""


class GgdStatsPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.config = config or {}
        self.data_dir = StarTools.get_data_dir(PLUGIN_NAME)
        legacy_state = self.data_dir.parent / LEGACY_PLUGIN_NAME / "state.json"
        if not (self.data_dir / "state.json").exists() and legacy_state.exists():
            shutil.copy2(legacy_state, self.data_dir / "state.json")  # keep bound accounts and subscriptions
        self.store = Store(self.data_dir / "state.json")
        self.client = GaggleClient(str(self.config.get("proxy", "") or ""))
        self.renderer = CardRenderer(Path(__file__).parent, self.data_dir / "icons", self.data_dir / "renders")
        self.matches: dict[str, dict] = {}  # recently loaded match timelines
        self.recent: dict[str, dict] = {}  # umo -> {"uid", "matches"} from the last /鹅鸭杀 战绩
        self._task: asyncio.Task | None = None

    async def initialize(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._poll_loop())

    async def terminate(self) -> None:
        if self._task is not None:
            self._task.cancel()
        await self.client.close()
        await self.renderer.close()

    # ================================================================ helpers
    @staticmethod
    def _args(event: AstrMessageEvent, names: set[str]) -> list[str]:
        """Words after the sub-command, e.g. ["U0561…"] for "/鹅鸭杀 对局 U0561…"."""
        words = event.get_message_str().strip().split()
        for i, word in enumerate(words[:3]):
            if word.lstrip("/／") in names:
                return words[i + 1:]
        return []

    @staticmethod
    def _owner(event: AstrMessageEvent) -> str:
        return f"{event.get_platform_id()}:{event.get_sender_id()}"

    @staticmethod
    def _text(event: AstrMessageEvent, text: str):
        return event.plain_result(text).use_t2i(False).use_markdown(False)

    @staticmethod
    def _chain(components: list) -> MessageChain:
        return MessageChain(components).use_t2i(False).use_markdown(False)

    def _label(self, uid: str) -> str:
        acc = self.store.accounts.get(uid) or {}
        return acc.get("alias") or acc.get("nickname") or uid

    async def _load_match(self, match_id: str, file_name: str = "") -> dict | None:
        if match_id not in self.matches:
            raw = await self.client.fetch_match(match_id, file_name)
            if raw is None:
                return None
            if len(self.matches) >= MATCH_CACHE_SIZE:
                self.matches.pop(next(iter(self.matches)))
            self.matches[match_id] = raw
        return self.matches[match_id]

    async def _match_list(self, uid: str, acc: dict) -> dict:
        """The account's dashboard data; keeps the stored refresh token current and flags expired logins."""
        try:
            body, refresh_token = await self.client.fetch_match_list(uid, acc["refresh_token"])
        except LoginExpired:
            acc["expired"] = True
            self.store.save()
            raise
        if refresh_token != acc["refresh_token"]:
            acc["refresh_token"] = refresh_token
            self.store.save()
        return body

    # ================================================================ rendering
    async def _role_icons(self, role_ids: set[int]) -> dict[int, str]:
        """Icons for these roles; ones missing from the plugin's bundled set are downloaded from gaggle.fun once."""
        icon_dir = self.data_dir / "icons"
        icon_dir.mkdir(exist_ok=True)
        for role_id in self.renderer.missing_icons(role_ids):
            data = await self.client.fetch_role_icon(gd.role_icon_names(role_id))
            if not data:
                continue
            with Image.open(io.BytesIO(data)) as im:
                im.thumbnail((ICON_SIZE, ICON_SIZE))
                im.save(icon_dir / f"{role_id}.png", "PNG")
        return self.renderer.icons(role_ids)

    async def _card(self, template: str, name: str, umo: str, **context):
        """The card as an image component: rendered by the local browser, else by AstrBot's text-to-image service."""
        html = self.renderer.html(template, **context)
        try:
            return Comp.Image.fromFileSystem(str(await self.renderer.screenshot(html, name)))
        except Exception as exc:
            logger.warning(f"[ggd] 本地浏览器渲染失败，改用 AstrBot 文转图：{exc}")
        options = screenshot_options(name, quality=85)
        ref = await self.html_render(html, {}, return_url=False, options=options, umo=umo)
        return Comp.Image.fromURL(ref) if ref.startswith("http") else Comp.Image.fromFileSystem(ref)

    async def _command_result(self, event, kind, fallback, *, message="", tip="", cmd="", **values):
        if self.config.get("output_mode", "image") == "image":
            try:
                context = self.renderer.command_context(
                    kind, scope="本会话" if event.is_private_chat() else "本群",
                    message=message, tip=tip, cmd=cmd, **values)
                image = await self._card("commands", kind, event.unified_msg_origin, **context)
            except Exception as exc:
                logger.warning(f"[ggd] {kind} 卡片渲染失败，改发文字：{exc}")
            else:
                parts = [image]
                if kind == "binding":
                    parts.append(Comp.Plain(fallback))
                return event.chain_result(parts).use_t2i(False).use_markdown(False)
        return self._text(event, fallback)

    async def _match_components(self, raw: dict, highlight: set[str], umo: str) -> list:
        view = parse_match(raw, highlight)
        if self.config.get("output_mode", "image") == "image":
            try:
                icons = await self._role_icons({p["role_id"] for team in view["teams"] for p in team["players"]})
                ui = {**self.renderer.ui, "poster": self.renderer.poster(view["map_id"], 1600)}
                card = await self._card("match_fusion", view["match_id"], umo, view=view, icons=icons, ui=ui)
                return [card]
            except Exception as exc:
                logger.warning(f"[ggd] 对局图片渲染失败，改发文字：{exc}")
        return [Comp.Plain(match_text(view))]

    async def _daily_components(self, umo: str, uids: set[str], day_start: int) -> list | None:
        """The daily report of these players for the day starting at day_start, or None if they played nothing."""
        records = self.store.records_for(uids, day_start, day_start + DAY_MS)
        if not records:
            return None
        daily = build_daily(records, day_start)
        if self.config.get("output_mode", "image") == "image":
            try:
                icons = await self._role_icons({r["role"] for r in records})
                ui = {**self.renderer.ui, "poster": self.renderer.poster(daily["top_map_id"], 1600),
                      "posters": {m["map_id"]: self.renderer.poster(m["map_id"], 400) for m in daily["matches"]}}
                return [await self._card("daily_viz", f"daily-{daily['day']}", umo, daily=daily, icons=icons, ui=ui)]
            except Exception as exc:
                logger.warning(f"[ggd] 日报图片渲染失败，改发文字：{exc}")
        return [Comp.Plain(daily_text(daily))]

    def _report_hour(self) -> int:
        return min(23, max(0, int(self.config.get("daily_report_hour", 0))))

    def _day_start(self, when: float) -> int:
        """Start (ms) of the calendar day (00:00 local time) containing the given time (seconds)."""
        local = time.localtime(when)
        midnight = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))
        return int(midnight * 1000)

    async def _match_reply(self, event: AstrMessageEvent, match_id: str, file_name: str, highlight: set[str]):
        try:
            raw = await self._load_match(match_id, file_name)
        except GaggleError as exc:
            return self._text(event, f"⚠️ {exc}")
        if raw is None:
            return self._text(event, f"没有找到对局 {match_id}，可能 ID 有误，或数据已超过官方保留期限（一年）")
        components = await self._match_components(raw, highlight, event.unified_msg_origin)
        return event.chain_result(components).use_t2i(False).use_markdown(False)

    # ================================================================ commands
    @filter.command_group("鹅鸭杀", alias={"ggd"})
    def ggd(self):
        """鹅鸭星枢 · 鹅鸭杀战绩助手"""

    @ggd.command("帮助", alias={"help"})
    async def ggd_help(self, event: AstrMessageEvent):
        """查看鹅鸭星枢的用法"""
        yield await self._command_result(event, "help", HELP)

    @ggd.command("对局", alias={"查询", "match"})
    async def ggd_match(self, event: AstrMessageEvent):
        """查看对局：/鹅鸭杀 对局 <链接|对局ID|战绩列表序号>"""
        target = " ".join(self._args(event, {"对局", "查询", "match"}))
        recent = self.recent.get(event.unified_msg_origin, {"uid": "", "matches": []})
        if target.isdigit() and 1 <= int(target) <= len(recent["matches"]):
            entry = recent["matches"][int(target) - 1]
            yield await self._match_reply(event, entry["matchId"], entry.get("fileName", ""), {recent["uid"]})
            return
        match_ids = find_match_ids(target)
        if not match_ids:
            yield self._text(event, "用法：/鹅鸭杀 对局 <对局链接或对局ID>，或先发 /鹅鸭杀 战绩 再用序号查看")
            return
        highlight = set(self.store.subscribed(event.unified_msg_origin))
        yield await self._match_reply(event, match_ids[0], "", highlight)

    @ggd.command("战绩", alias={"最近", "stats"})
    async def ggd_stats(self, event: AstrMessageEvent):
        """账号战绩总览和最近对局：/鹅鸭杀 战绩 [账号]"""
        found = self._pick_account(event, " ".join(self._args(event, {"战绩", "最近", "stats"})))
        if isinstance(found, str):
            yield self._text(event, found)
            return
        uid, acc = found
        try:
            body = await self._match_list(uid, acc)
        except LoginExpired:
            text = f"{self._label(uid)} 的登录已失效，请账号主人私聊机器人重新登录或绑定"
            yield await self._command_result(event, "expired", text, message=text,
                                             tip="私聊发送", cmd="/鹅鸭杀 登录 或 /鹅鸭杀 绑定")
            return
        except GaggleError as exc:
            yield self._text(event, f"⚠️ {exc}")
            return
        matches = sorted(body.get("latestMatches") or [], key=lambda m: m.get("startAt") or 0, reverse=True)
        matches = matches[:RECENT_COUNT]
        self.recent[event.unified_msg_origin] = {"uid": uid, "matches": matches}
        alias = self._label(uid)
        yield await self._command_result(event, "stats", stats_text(alias, body, matches),
                                         **stats_data(alias, acc.get("nickname"), body, matches))

    @ggd.command("日报", alias={"daily"})
    async def ggd_daily(self, event: AstrMessageEvent):
        """本会话订阅账号的鹅鸭杀日报：/鹅鸭杀 日报 [昨天|月-日]"""
        args = self._args(event, {"日报", "daily"})
        umo = event.unified_msg_origin
        uids = set(self.store.subscribed(umo))
        if not uids:
            uids = {uid for uid, acc in self.store.accounts.items() if acc.get("owner") == self._owner(event)}
        if not uids:
            yield self._text(event, "本会话还没有订阅账号，先发送 /鹅鸭杀 订阅 <账号>")
            return
        day_start = self._day_start(time.time())
        word = args[0] if args else "今天"
        date = re.fullmatch(r"(?:(\d{4})-)?(\d{1,2})-(\d{1,2})", word)
        if word == "昨天":
            day_start -= DAY_MS
        elif date:
            year = int(date.group(1) or time.localtime().tm_year)
            midnight = time.mktime((year, int(date.group(2)), int(date.group(3)), 0, 0, 0, 0, 0, -1))
            day_start = int(midnight * 1000)
        elif word != "今天":
            yield self._text(event, "用法：/鹅鸭杀 日报 [今天|昨天|月-日]，例如 /鹅鸭杀 日报 12-16")
            return
        components = await self._daily_components(umo, uids, day_start)
        if components is None:
            day = time.strftime("%m月%d日", time.localtime(day_start / 1000))
            text = f"{day}没有记录到对局。日报统计的是订阅后机器人自动检查到的新对局，最多保留 8 天"
            yield await self._command_result(event, "empty", text, message=f"{day}没有记录到对局",
                                             tip="只统计订阅后自动记录的对局，最多保留 8 天")
            return
        yield event.chain_result(components).use_t2i(False).use_markdown(False)

    def _pick_account(self, event: AstrMessageEvent, name: str) -> tuple[str, dict] | str:
        """The named account, else the only one this sender bound, else the only one this session follows."""
        accounts = self.store.accounts
        if name:
            return self.store.find_account(name) or f"没有找到账号 {name}，发送 /鹅鸭杀 账号 查看已绑定的账号"
        mine = [(uid, acc) for uid, acc in accounts.items() if acc.get("owner") == self._owner(event)]
        followed = [(uid, accounts[uid]) for uid in self.store.subscribed(event.unified_msg_origin) if uid in accounts]
        for candidates in (mine, followed):
            if len(candidates) == 1:
                return candidates[0]
        if not accounts:
            return "还没有绑定账号。请私聊机器人：/鹅鸭杀 登录 <邮箱> <密码>，或 /鹅鸭杀 绑定 查看令牌绑定方法"
        return "请指定账号：/鹅鸭杀 战绩 <账号>（已绑定：" + "、".join(self._label(u) for u in accounts) + "）"

    @ggd.command("登录", alias={"login"})
    async def ggd_login(self, event: AstrMessageEvent):
        """用 Gaggle 邮箱密码绑定账号（仅私聊）：/鹅鸭杀 登录 <邮箱> <密码> [备注名]"""
        if not event.is_private_chat():
            yield self._text(event, "请私聊机器人登录，不要在群里发送密码。如果刚才已经发出，建议尽快修改 Gaggle 密码。")
            return
        args = self._args(event, {"登录", "login"})
        if len(args) < 2:
            usage = "用法：/鹅鸭杀 登录 <邮箱> <密码> [备注名]\nGoogle / Apple 登录的账号请发送 /鹅鸭杀 绑定"
            yield await self._command_result(event, "binding", usage)
            return
        try:
            login = await self.client.password_login(args[0], args[1])
        except GaggleError as exc:
            yield self._text(event, f"⚠️ {exc}")
            return
        yield await self._bind(event, login["uid"], login["refresh_token"], " ".join(args[2:]))

    @ggd.command("绑定", alias={"token"})
    async def ggd_bind(self, event: AstrMessageEvent):
        """用登录令牌绑定 Google / Apple 账号（仅私聊）：/鹅鸭杀 绑定 <令牌> [备注名]"""
        args = self._args(event, {"绑定", "token"})
        if not event.is_private_chat():
            yield self._text(event, "请私聊机器人绑定，令牌等同于登录状态，不要发在群里。")
            return
        if not args:
            yield await self._command_result(event, "binding", TOKEN_GUIDE)
            return
        try:
            login = await self.client.refresh_login(args[0])
        except LoginExpired:
            yield self._text(event, "⚠️ 令牌无效或已过期，请在 gaggle.fun 重新登录后再取一次")
            return
        except GaggleError as exc:
            yield self._text(event, f"⚠️ {exc}")
            return
        yield await self._bind(event, login["uid"], login["refresh_token"], " ".join(args[1:]))

    async def _bind(self, event: AstrMessageEvent, uid: str, refresh_token: str, alias: str):
        try:
            body, refresh_token = await self.client.fetch_match_list(uid, refresh_token)
        except GaggleError as exc:
            return self._text(event, f"⚠️ 登录成功，但读取对局列表失败：{exc}")
        matches = sorted(body.get("latestMatches") or [], key=lambda m: m.get("startAt") or 0, reverse=True)
        nickname = ""
        if matches:
            try:
                raw = await self._load_match(matches[0]["matchId"], matches[0].get("fileName", ""))
                nickname = ((raw or {}).get("playerData", {}).get(uid) or {}).get("nickname", "")
            except GaggleError:
                pass
        alias = alias or nickname or f"账号{len(self.store.accounts) + 1}"
        taken = self.store.find_account(alias)
        if taken and taken[0] != uid:
            return self._text(event, f"名称 {alias} 已被其他账号使用，请在命令末尾加一个备注名")
        self.store.accounts[uid] = {
            "alias": alias,
            "nickname": nickname,
            "refresh_token": refresh_token,
            "owner": self._owner(event),
            "seen": [m["matchId"] for m in matches if m.get("matchId")][:SEEN_LIMIT],
            "expired": False,
        }
        self.store.save()
        text = (f"✅ 已绑定 {alias}（游戏昵称：{nickname or '未知'}，最近 {len(matches)} 场对局）\n"
                f"在要接收推送的群里发送：/鹅鸭杀 订阅 {alias}")

        return await self._command_result(
            event, "bound", text, message=f"{alias} · 游戏昵称 {nickname or '未知'} · 已读取 {len(matches)} 场对局",
            tip="到接收推送的群里发送", cmd=f"/鹅鸭杀 订阅 {alias}")

    @ggd.command("账号", alias={"accounts", "订阅列表"})
    async def ggd_accounts(self, event: AstrMessageEvent):
        """已绑定的账号和本会话的订阅"""
        if not self.store.accounts:
            text = "还没有绑定账号。私聊机器人发送 /鹅鸭杀 登录 或 /鹅鸭杀 绑定"
            yield await self._command_result(event, "no_accounts", text, message="私聊机器人绑定 Gaggle 账号后即可查询战绩。",
                                             tip="私聊发送", cmd="/鹅鸭杀 登录 或 /鹅鸭杀 绑定")
            return
        followed = set(self.store.subscribed(event.unified_msg_origin))
        lines = ["已绑定的鹅鸭杀账号："]
        for uid, acc in self.store.accounts.items():
            state = "登录失效" if acc.get("expired") else "正常"
            sub = "｜本会话已订阅" if uid in followed else ""
            lines.append(f"· {self._label(uid)}（昵称 {acc.get('nickname') or '未知'}）{state}{sub}")
        accounts = [dict(alias=self._label(uid), nick=acc.get("nickname") or "未知",
                         expired=bool(acc.get("expired")), followed=uid in followed)
                    for uid, acc in self.store.accounts.items()]
        yield await self._command_result(event, "accounts", "\n".join(lines), accounts=accounts)

    def _resolve(self, names: list[str]) -> tuple[list[str], list[str]]:
        """Account uids for the given names ("全部" = every account), plus names that matched nothing."""
        if names == ["全部"]:
            return list(self.store.accounts), []
        uids, unknown = [], []
        for name in names:
            found = self.store.find_account(name)
            if found:
                uids.append(found[0])
            else:
                unknown.append(name)
        return uids, unknown

    @ggd.command("订阅", alias={"subscribe"})
    async def ggd_subscribe(self, event: AstrMessageEvent):
        """在本会话推送账号的新对局：/鹅鸭杀 订阅 <账号…|全部>"""
        uids, unknown = self._resolve(self._args(event, {"订阅", "subscribe"}))
        if not uids:
            yield self._text(event, "用法：/鹅鸭杀 订阅 <账号…|全部>" + (f"\n没有找到：{'、'.join(unknown)}" if unknown else ""))
            return
        umo = event.unified_msg_origin
        for uid in uids:
            self.store.subscribe(umo, uid)
        self._remember_group(umo)
        self.store.save()
        interval = max(60, int(self.config.get("poll_interval", 120)))
        lines = [f"✅ 本会话会推送 {'、'.join(self._label(u) for u in uids)} 的新对局（约每 {interval} 秒检查一次）"]
        if unknown:
            lines.append(f"没有找到：{'、'.join(unknown)}")
        if event.get_platform_name() == "qq_official" and not event.is_private_chat():
            lines.append("主动推送失败时，在群里 @ 机器人可补发战绩。")
        yield await self._command_result(event, "subscribed", "\n".join(lines),
                                         message=lines[0].removeprefix("✅ "),
                                         tip=" ".join(lines[1:]) or "查看订阅",
                                         cmd="" if lines[1:] else "/鹅鸭杀 账号")

    @ggd.command("退订", alias={"unsubscribe", "取消订阅"})
    async def ggd_unsubscribe(self, event: AstrMessageEvent):
        """停止在本会话推送：/鹅鸭杀 退订 <账号…|全部>"""
        names = self._args(event, {"退订", "unsubscribe", "取消订阅"})
        umo = event.unified_msg_origin
        uids, unknown = (list(self.store.subscribed(umo)), []) if names == ["全部"] else self._resolve(names)
        removed = [uid for uid in uids if self.store.unsubscribe(umo, uid)]
        self.store.save()
        if not removed:
            yield self._text(event, "本会话没有订阅这些账号" + (f"（没有找到：{'、'.join(unknown)}）" if unknown else ""))
            return
        labels = "、".join(self._label(u) for u in removed)
        yield await self._command_result(event, "unsubscribed", f"已退订：{labels}",
                                         message=f"本会话已停止接收 {labels} 的新对局",
                                         tip="查看订阅", cmd="/鹅鸭杀 账号")

    @ggd.command("解绑", alias={"unbind"})
    async def ggd_unbind(self, event: AstrMessageEvent):
        """删除绑定的账号（绑定者或管理员）：/鹅鸭杀 解绑 <账号>"""
        found = self.store.find_account(" ".join(self._args(event, {"解绑", "unbind"})))
        if not found:
            yield self._text(event, "用法：/鹅鸭杀 解绑 <账号>，发送 /鹅鸭杀 账号 查看已绑定的账号")
            return
        uid, acc = found
        if acc.get("owner") != self._owner(event) and not event.is_admin():
            yield self._text(event, "只有绑定者（在私聊里）或 AstrBot 管理员可以解绑这个账号")
            return
        label = self._label(uid)
        self.store.remove_account(uid)
        self.store.save()
        text = f"已解绑 {label}，相关订阅已一并取消"
        yield await self._command_result(event, "unbound", text, message=text,
                                         tip="重新绑定请私聊机器人", cmd="/鹅鸭杀 绑定")

    # ================================================================ auto parse + queued pushes
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE, priority=sys.maxsize)
    async def pending_mention(self, event: AstrMessageEvent):
        """Handle a bare mention before AstrBot's empty-mention waiter (maxsize - 1)."""
        umo = event.unified_msg_origin
        if not self.store.has_pending(umo) or event.get_platform_name() != "qq_official":
            return
        parts = [p for p in event.get_messages() if not (isinstance(p, Comp.Plain) and not p.text.strip())]
        if len(parts) != 1 or not isinstance(parts[0], Comp.At) or str(parts[0].qq) != str(event.get_self_id()):
            return
        logger.info("[ggd] 收到单独 @，检查本群待补发战绩")
        if await self._flush_pending(event):
            event.stop_event()

    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        umo = event.unified_msg_origin
        if self.store.has_pending(umo):
            await self._flush_pending(event)
        text = event.get_message_str().strip()
        words = text.split()
        if words and words[0][:1] in ("/", "／") and words[0].lstrip("/／") in COMMAND_WORDS:
            # With an empty wake prefix (the QQ official setup) AstrBot keeps the "/" and its command matching
            # never fires for "/鹅鸭杀 …", so those messages are dispatched here.
            handler = SUBCOMMANDS.get(words[1] if len(words) > 1 else "", "ggd_help")
            async for result in getattr(self, handler)(event):
                yield result
            event.stop_event()
            return
        if not self.config.get("auto_parse", True) or (words and words[0] in COMMAND_WORDS):
            return
        match_ids = find_match_ids(text)
        if match_ids:
            yield await self._match_reply(event, match_ids[0], "", set(self.store.subscribed(umo)))

    async def _flush_pending(self, event: AstrMessageEvent) -> bool:
        """Deliver queued pushes as replies to this message (QQ allows replies where proactive sends fail)."""
        umo = event.unified_msg_origin
        handled = False
        for _ in range(FLUSH_PER_MESSAGE):
            items = self.store.take_pending(umo, 1)
            if not items:
                break
            item = items[0]
            key, uids = item["match_id"], set(item["uids"])
            try:
                if key.startswith(DAILY_PREFIX):
                    components = await self._daily_components(umo, uids, int(key[len(DAILY_PREFIX):]))
                else:
                    raw = await self._load_match(key)
                    if raw is None:
                        raise GaggleError("对局详情暂不可用")
                    components = await self._match_components(raw, set(), umo)
                if components:
                    handled = True
                    if event.get_platform_name() == "qq_official" and not event.is_private_chat():
                        await self._send_push(umo, components, key, reply=event)
                    else:
                        await event.send(self._chain(components))
                self.store.mark_pushed(umo, key)
            except Exception as exc:
                logger.warning(f"[ggd] 补发 {key} 到 {umo} 失败：{exc}")
                self.store.queue(umo, key, uids)
                break
        self.store.save()
        return handled

    # ================================================================ polling
    async def _poll_loop(self) -> None:
        await asyncio.sleep(15)
        while True:
            try:
                await self._poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[ggd] 检查新对局时出错")
            try:
                await self._push_daily()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("[ggd] 推送日报时出错")
            await asyncio.sleep(max(60, int(self.config.get("poll_interval", 120))))

    async def _poll_once(self) -> None:
        for umo in self.store.data["subs"]:
            self._remember_group(umo)
        window_ms = max(10, int(self.config.get("push_window_minutes", 360))) * 60_000
        now_ms = time.time() * 1000
        new: dict[str, dict] = {}
        for uid in self.store.watched_uids():
            acc = self.store.accounts.get(uid)
            if not acc or acc.get("expired"):
                continue
            try:
                body = await self._match_list(uid, acc)
            except LoginExpired:
                await self._announce(uid, f"⚠️ 鹅鸭杀账号 {self._label(uid)} 的登录已失效，已暂停推送。"
                                          "请账号主人私聊机器人重新 /鹅鸭杀 登录 或 /鹅鸭杀 绑定")
                continue
            except GaggleError as exc:
                logger.info(f"[ggd] 读取 {self._label(uid)} 的对局列表失败：{exc}")
                continue
            matches = [m for m in body.get("latestMatches") or [] if m.get("matchId")]
            seen = set(acc.get("seen", []))
            skipped = []
            for m in matches:
                ended = m.get("endAt") or m.get("startAt") or 0
                if not ended:
                    continue
                if m["matchId"] in seen or m.get("role") == gd.SPECTATOR_ROLE or now_ms - ended > window_ms:
                    skipped.append(m["matchId"])
                    continue
                entry = new.setdefault(m["matchId"], {"file_name": m.get("fileName", ""), "start": ended, "uids": set()})
                entry["uids"].add(uid)
            acc["seen"] = list(dict.fromkeys(skipped + acc.get("seen", [])))[:SEEN_LIMIT]
        self.store.save()
        for match_id, entry in sorted(new.items(), key=lambda item: item[1]["start"]):
            try:
                if not await self._push_match(match_id, entry):
                    continue
            except Exception:
                logger.exception(f"[ggd] 处理新对局 {match_id} 失败，下次重试")
                continue
            for uid in entry["uids"]:
                acc = self.store.accounts.get(uid)
                if acc:
                    acc["seen"] = [match_id, *acc.get("seen", [])][:SEEN_LIMIT]
            self.store.save()

    async def _push_match(self, match_id: str, entry: dict) -> bool:
        try:
            raw = await self._load_match(match_id, entry["file_name"])
        except GaggleError as exc:
            logger.info(f"[ggd] 读取新对局 {match_id} 失败，下次重试：{exc}")
            raw = None
        if raw is None:
            return False
        self.store.add_records(match_id, match_records(parse_match(raw)))
        for umo, uids in self.store.sessions_for(entry["uids"]).items():
            if self.store.was_pushed(umo, match_id):
                continue
            try:
                components = await self._match_components(raw, set(), umo)
                await self._send_push(umo, components, match_id)
                self.store.mark_pushed(umo, match_id)
            except Exception as exc:
                logger.warning(f"[ggd] 推送对局 {match_id} 到 {umo} 失败，等该会话下次有消息时补发：{exc}")
                self.store.queue(umo, match_id, uids)
        return True

    async def _push_daily(self) -> None:
        """At daily_report_hour each day, send the previous calendar day's report to every active session."""
        now = time.time()
        today_start = self._day_start(now)
        push_at = today_start + self._report_hour() * 3600 * 1000
        day_start = today_start - DAY_MS
        if not self.config.get("daily_report", True) or now * 1000 < push_at or self.store.data["daily_last"] >= day_start:
            return
        self.store.data["daily_last"] = day_start
        if now * 1000 - push_at > DAILY_LATE_MS:
            self.store.save()
            return
        key = f"{DAILY_PREFIX}{day_start}"
        for umo, subs in list(self.store.data["subs"].items()):
            uids = set(subs)
            if not self.store.records_for(uids, day_start, day_start + DAY_MS):
                continue
            try:
                components = await self._daily_components(umo, uids, day_start)
                if not components:
                    continue
                await self._send_push(umo, components, key)
                self.store.mark_pushed(umo, key)
            except Exception as exc:
                logger.warning(f"[ggd] 推送日报到 {umo} 失败，等该会话下次有消息时补发：{exc}")
                self.store.queue(umo, key, uids)
        self.store.save()

    def _remember_group(self, umo: str) -> None:
        platform_id, message_type, session_id = (umo.split(":", 2) + ["", ""])[:3]
        if message_type != "GroupMessage":
            return
        platform = self.context.get_platform_inst(platform_id)
        if platform and platform.meta().name == "qq_official":
            scene = getattr(platform, "_session_scene", {}).get(session_id.rsplit("_", 1)[-1])
            known = self.store.data.setdefault("qq_groups", [])
            if scene == "group" and umo not in known:
                known.append(umo)
            elif scene and scene != "group" and umo in known:
                known.remove(umo)

    async def _send_push(self, umo: str, components: list, key: str, *, reply=None) -> None:
        """Require a receipt on QQ groups. Only replies use the current inbound message ID."""
        platform_id, message_type, session_id = (umo.split(":", 2) + ["", ""])[:3]
        platform = self.context.get_platform_inst(platform_id)
        if message_type == "GroupMessage" and platform and platform.meta().name == "qq_official":
            group = session_id.rsplit("_", 1)[-1]
            scene = getattr(platform, "_session_scene", {}).get(group)
            known = self.store.data.get("qq_groups", [])
            if not scene and umo not in known:
                raise RuntimeError("等待群消息确认 QQ 会话类型")
            if scene == "group" or (not scene and umo in known):
                if reply is None and not getattr(platform, "_allow_group_proactive_send", True):
                    raise RuntimeError("适配器已关闭群主动推送")
                client = platform.client
                image = next((c for c in components if isinstance(c, Comp.Image)), None)
                if image is not None:
                    from astrbot.core.platform.sources.qqofficial.qqofficial_message_event import QQOfficialMessageEvent

                    media = await QQOfficialMessageEvent.upload_group_and_c2c_image(
                        SimpleNamespace(bot=client), await image.convert_to_base64(),
                        QQOfficialMessageEvent.IMAGE_FILE_TYPE, group_openid=group)
                    payload = {"msg_type": 7, "media": media}
                else:
                    payload = {"msg_type": 0, "content": "".join(c.text for c in components)}
                mode = "回复补发" if reply is not None else "主动发送"
                if reply is not None:
                    msg_id = reply.message_obj.message_id
                    if not msg_id or reply.unified_msg_origin != umo:
                        raise RuntimeError("缺少本群消息 ID")
                    payload.update(msg_id=msg_id, msg_seq=1 + secrets.randbelow(10000))
                try:
                    result = await client.api.post_group_message(group_openid=group, **payload)
                except Exception as exc:
                    logger.warning(f"[ggd] QQ 群{mode} {key} 被拒或异常，code={getattr(exc, 'code', None)}")
                    raise
                receipt = result.get("id") if isinstance(result, dict) else getattr(result, "id", None)
                if not receipt:
                    raise RuntimeError(f"QQ 群{mode}未返回消息 ID")
                logger.info(f"[ggd] QQ 群{mode} {key} 成功，回执尾号 {str(receipt)[-6:]}")
                return
        if reply is not None:
            await reply.send(self._chain(components))
            return
        if not await self.context.send_message(umo, self._chain(components)):
            raise RuntimeError("找不到该会话所在的平台")

    async def _announce(self, uid: str, text: str) -> None:
        for umo in self.store.sessions_for({uid}):
            try:
                component = Comp.Plain(text)
                if self.config.get("output_mode", "image") == "image":
                    try:
                        context = self.renderer.command_context(
                            "expired", message=f"{self._label(uid)} 的战绩推送已暂停，请账号主人私聊机器人。",
                            tip="重新登录或绑定", cmd="/鹅鸭杀 登录 或 /鹅鸭杀 绑定")
                        component = await self._card("commands", "expired", umo, **context)
                    except Exception as exc:
                        logger.warning(f"[ggd] 登录提醒改发文字：{exc}")
                await self.context.send_message(umo, self._chain([component]))
            except Exception as exc:
                logger.warning(f"[ggd] 发送提醒到 {umo} 失败：{exc}")
