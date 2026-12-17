"""Presentation data for commands and status cards."""
from . import gamedata as gd
from .match import local_time

COVERS = {
    "help": ("指令手册", 11, "/鹅鸭杀"),
    "stats": ("个人战绩", "investigation", "/鹅鸭杀 战绩"),
    "accounts": ("账号列表", 2, "/鹅鸭杀 账号"),
    "binding": ("绑定指南", 3, "/鹅鸭杀 绑定"),
}

NOTICES = {
    "no_accounts": ("账号列表", "暂无账号", 2, "55%", "gold"),
    "bound": ("账号绑定", "绑定成功", 10, "43%", "mint"),
    "subscribed": ("订阅", "订阅成功", 11, "44%", "mint"),
    "unsubscribed": ("订阅", "已退订", 0, "42%", "blue"),
    "unbound": ("账号绑定", "已解绑", 8, "46%", "blue"),
    "expired": ("登录状态", "登录失效", 13, "46%", "coral"),
    "empty": ("每日战报", "暂无对局", 5, "52%", "gold"),
}


def stats_data(alias, nickname, body, matches):
    def number(value):
        return f"{round(value, 1):g}" if isinstance(value, (int, float)) else "–"

    sides = []
    breakdown = body.get("rolesBreakdown") or {}
    for icon, key, name in [(1, "goose", "鹅"), (2, "duck", "鸭"), (3, "neutral", "中立")]:
        item = breakdown.get(key) or {}
        sides.append(dict(name=name, icon=icon, count=item.get("timesPlayed") or 0,
                          rate=number(item.get("winRate"))))
    recent = []
    for match in matches:
        role = match.get("role", 0)
        map_id = match.get("map", 255)
        recent.append(dict(time=local_time(match.get("startAt")), mode=gd.mode_name(match.get("mode", 255)),
                           map_id=map_id, map=gd.map_name(map_id), role_id=role, role=gd.role_name(role),
                           faction=match.get("faction", 0), kills=match.get("kills", 0),
                           spectator=role == gd.SPECTATOR_ROLE, win=bool(match.get("win"))))
    played = [m for m in recent if not m["spectator"]]
    wins = sum(m["win"] for m in played)
    stats = dict(total=number(body.get("totalGamePlayed")), win_rate=number(body.get("winRate")),
                 level=number(body.get("playerLv")), kills=number(body.get("kills")),
                 accuracy=number(body.get("votingAccuracy")), survival=number(body.get("turnsSurvived")),
                 recent=recent, recent_wins=wins, losses=len(played) - wins)
    return dict(stats=stats, sides=sides, accounts=[dict(alias=alias, nick=nickname or alias)])
