"""Aggregate one day of the bound players' matches into a display-ready daily report view."""

from __future__ import annotations

import time
from collections import Counter

from . import gamedata as gd
from .match import WEEKDAYS, duration, local_time

FACTIONS = [(gd.GOOSE, "goose"), (gd.DUCK, "duck"), (gd.NEUTRAL, "neutral")]


def _votes_cast(view: dict) -> Counter:
    """How many times each player voted for someone (skips not counted) across the match's meetings."""
    cast = Counter()
    for rnd in view["rounds"]:
        meeting = rnd["meeting"]
        for vote in meeting["votes"] if meeting else []:
            if vote["target"]:
                cast.update(voter["uid"] for voter in vote["voters"])
    return cast


def match_records(view: dict, uids=None) -> list[dict]:
    """One record per player in a parsed match (only these uids when given): what the daily report is built from.

    Groups play in their own lobbies, so the plugin keeps everyone in the match. A goose's voting accuracy is its
    correct votes out of the votes it cast for a player; other factions have none."""
    cast = _votes_cast(view)
    records = []
    for team in view["teams"]:
        for p in team["players"]:
            if uids is not None and p["uid"] not in uids:
                continue
            accuracy = None
            if p["faction"] == gd.GOOSE and cast[p["uid"]]:
                accuracy = min(100, round(100 * p["correct_votes"] / cast[p["uid"]]))
            records.append({
                "uid": p["uid"], "nickname": p["nickname"],
                "match_id": view["match_id"], "start_at": view["start_at"], "end_at": view["end_at"],
                "map": view["map_id"], "mode": view["mode_id"], "players": view["player_count"],
                "winning_faction": view["winning_faction"], "winner_short": view["winner_short"],
                "role": p["role_id"], "faction": p["faction"], "win": p["win"], "kills": p["kills"],
                "correct_votes": p["correct_votes"], "voting_accuracy": accuracy,
                "status": p["status"], "death_round": p["death_round"], "tags": p["tags"],
            })
    return records


def _longest_win_streak(results) -> int:
    best = run = 0
    for win in results:
        run = run + 1 if win else 0
        best = max(best, run)
    return best


def _hours_minutes(ms: int) -> str:
    minutes = ms // 60000
    return f"{minutes // 60}小时{minutes % 60:02d}分" if minutes >= 60 else f"{minutes}分钟"


def _highlight_text(r: dict) -> str:
    parts = []
    if "刀王" in r["tags"]:
        parts.append(f"连刀{r['kills']}人")
    if "贼喊捉贼" in r["tags"]:
        parts.append("贼喊捉贼")
    if "冤投" in r["tags"]:
        parts.append(f"第{r['death_round']}轮被冤投出局")
    if "首刀" in r["tags"]:
        parts.append("第1轮遭首刀")
    return "，".join(parts)


def _player_summary(uid: str, rs: list[dict]) -> dict:
    wins = sum(r["win"] for r in rs)
    role_id, role_count = Counter(r["role"] for r in rs).most_common(1)[0]
    accuracies = [r["voting_accuracy"] for r in rs if r.get("voting_accuracy") is not None]
    factions = []
    for faction, key in FACTIONS:
        played = [r for r in rs if r["faction"] == faction]
        if played:
            won = sum(r["win"] for r in played)
            factions.append({"key": key, "name": gd.faction_name(faction), "matches": len(played), "wins": won,
                             "win_rate": round(100 * won / len(played))})
    kills = sum(r["kills"] for r in rs)
    correct_votes = sum(r.get("correct_votes", 0) for r in rs)
    return {
        "uid": uid,
        "nickname": rs[-1]["nickname"],
        "matches": len(rs),
        "wins": wins,
        "losses": len(rs) - wins,
        "win_rate": round(100 * wins / len(rs)),
        "kills": kills,
        "correct_votes": correct_votes,
        "vote_accuracy": round(sum(accuracies) / len(accuracies)) if accuracies else None,
        "survival_rate": round(100 * sum(r["status"] == "alive" for r in rs) / len(rs)),
        "best_streak": _longest_win_streak(r["win"] for r in rs),
        "top_role": {"role_id": role_id, "role": gd.role_name(role_id), "count": role_count},
        "factions": factions,
        "results": [{"win": r["win"], "faction": r["faction"], "role_id": r["role"], "role": gd.role_name(r["role"]),
                     "time": local_time(r["start_at"], "%H:%M")} for r in rs],
        "tag_counts": dict(Counter(tag for r in rs for tag in r["tags"])),
        # ranking weight for the day's MVP: wins first, then kills and correct votes
        "score": wins * 3 + kills * 2 + correct_votes,
    }


def _awards(players: list[dict]) -> list[dict]:
    if not players:
        return []

    def leader(value, minimum):
        top = max(players, key=lambda p: value(p) or 0)
        return top if (value(top) or 0) >= minimum else None

    mvp = players[0]
    awards = [{"key": "mvp", "title": "今日MVP", "player": mvp, "value": f"{mvp['matches']}战{mvp['wins']}胜",
               "sentence": f"{mvp['nickname']}{mvp['matches']}战{mvp['wins']}胜，拿下今日MVP"}]
    if killer := leader(lambda p: p["kills"], 3):
        awards.append({"key": "kills", "title": "刀王", "player": killer, "value": f"{killer['kills']}刀",
                       "sentence": f"{killer['nickname']}单日{killer['kills']}刀登上刀王"})
    if streaker := leader(lambda p: p["best_streak"], 3):
        awards.append({"key": "streak", "title": "连胜王", "player": streaker, "value": f"{streaker['best_streak']}连胜",
                       "sentence": f"{streaker['nickname']}打出{streaker['best_streak']}连胜"})
    if voter := leader(lambda p: p["vote_accuracy"] if p["matches"] >= 3 else None, 60):
        awards.append({"key": "votes", "title": "神投手", "player": voter, "value": f"准确率{voter['vote_accuracy']}%",
                       "sentence": f"{voter['nickname']}投票准确率{voter['vote_accuracy']}%"})
    if survivor := leader(lambda p: p["survival_rate"] if p["matches"] >= 3 else None, 50):
        awards.append({"key": "survival", "title": "苟王", "player": survivor, "value": f"存活率{survivor['survival_rate']}%",
                       "sentence": f"{survivor['nickname']}{survivor['survival_rate']}%的对局活到了最后"})
    if wronged := leader(lambda p: p["tag_counts"].get("冤投", 0), 1):
        count = wronged["tag_counts"]["冤投"]
        awards.append({"key": "wronged", "title": "最冤", "player": wronged, "value": f"被冤投{count}次",
                       "sentence": f"{wronged['nickname']}今天被冤投{count}次"})
    return awards


def build_daily(records: list[dict], day_start_ms: int) -> dict:
    """records: match_records() output for every match that started inside the day."""
    records = sorted(records, key=lambda r: r["start_at"])
    by_player: dict[str, list[dict]] = {}
    for r in records:
        by_player.setdefault(r["uid"], []).append(r)
    players = sorted((_player_summary(uid, rs) for uid, rs in by_player.items()),
                     key=lambda p: (-p["score"], -p["win_rate"]))
    for rank, p in enumerate(players, 1):
        p["rank"] = rank

    matches: dict[str, dict] = {}
    for r in records:
        m = matches.setdefault(r["match_id"], {
            "match_id": r["match_id"], "time": local_time(r["start_at"], "%H:%M"),
            "duration": duration(r["start_at"], r["end_at"]), "duration_ms": max(0, r["end_at"] - r["start_at"]),
            "map": gd.map_name(r["map"]), "map_id": r["map"], "mode": gd.mode_name(r["mode"]),
            "mode_icon": gd.mode_icon_name(r["mode"]), "players": r["players"],
            "winning_faction": r["winning_faction"], "winner_short": r["winner_short"], "entries": [],
        })
        m["entries"].append({"uid": r["uid"], "nickname": r["nickname"], "role_id": r["role"],
                             "role": gd.role_name(r["role"]), "faction": r["faction"], "win": r["win"],
                             "kills": r["kills"], "status": r["status"], "tags": r["tags"]})
    match_list = list(matches.values())
    for m in match_list:
        wins = sum(e["win"] for e in m["entries"])
        m["result"] = "win" if wins == len(m["entries"]) else "loss" if wins == 0 else "mixed"

    highlights = [{"time": local_time(r["start_at"], "%H:%M"), "match_id": r["match_id"], "map": gd.map_name(r["map"]),
                   "mode": gd.mode_name(r["mode"]), "nickname": r["nickname"], "role_id": r["role"],
                   "role": gd.role_name(r["role"]), "faction": r["faction"], "win": r["win"], "tags": r["tags"],
                   "text": _highlight_text(r)}
                  for r in records if r["tags"]]

    factions = []
    for faction, key in FACTIONS:
        played = [r for r in records if r["faction"] == faction]
        won = sum(r["win"] for r in played)
        factions.append({"key": key, "name": gd.faction_name(faction), "matches": len(played), "wins": won,
                         "win_rate": round(100 * won / len(played)) if played else 0})

    hour_counts = Counter()
    for m in match_list:
        hour_counts[m["time"][:2]] += 1
    wins = sum(r["win"] for r in records)
    awards = _awards(players)
    day = time.localtime(day_start_ms / 1000)
    return {
        "day": time.strftime("%Y-%m-%d", day),
        "date": time.strftime("%m-%d", day),
        "date_cn": time.strftime("%Y年%m月%d日", day),
        "weekday": f"星期{WEEKDAYS[day.tm_wday]}",
        "first_time": match_list[0]["time"] if match_list else "-",
        "last_time": local_time(records[-1]["end_at"], "%H:%M") if records else "-",
        "match_count": len(match_list),
        "record_count": len(records),
        "wins": wins,
        "losses": len(records) - wins,
        "win_rate": round(100 * wins / len(records)) if records else 0,
        "kills": sum(r["kills"] for r in records),
        "play_time": _hours_minutes(sum(m["duration_ms"] for m in match_list)),
        "players": players,
        "awards": awards,
        "headline": awards[0]["sentence"] if awards else "今天没有对局",
        "subheads": [a["sentence"] for a in awards[1:]],
        "highlights": highlights,
        "matches": match_list,
        "maps": [{"map_id": map_id, "name": gd.map_name(map_id), "count": n}
                 for map_id, n in Counter(m["map_id"] for m in match_list).most_common()],
        "modes": [{"name": name, "count": n} for name, n in Counter(m["mode"] for m in match_list).most_common()],
        "top_map_id": Counter(m["map_id"] for m in match_list).most_common(1)[0][0] if match_list else None,
        "factions": factions,
        # in the order they come in the day, which starts at day_start_ms
        "hours": [{"hour": h, "count": hour_counts[h]}
                  for h in sorted(hour_counts, key=lambda h: (int(h) - day.tm_hour) % 24)],
    }


def daily_text(daily: dict) -> str:
    """The daily report as chat text, sent when the card cannot be rendered."""
    side_wins = Counter(m["winning_faction"] for m in daily["matches"])
    lines = [f"📰 鹅鸭杀日报 {daily['date_cn']} {daily['weekday']}",
             f"{daily['match_count']}场（鹅胜{side_wins[gd.GOOSE]} 鸭胜{side_wins[gd.DUCK]} 中立{side_wins[gd.NEUTRAL]}）｜"
             f"{len(daily['players'])}名玩家｜击杀{daily['kills']}｜{daily['play_time']}"]
    if daily["awards"]:
        lines.append("")
        lines.extend(f"🏅 {a['title']}：{a['player']['nickname']}（{a['value']}）" for a in daily["awards"])
    if daily["players"]:
        lines.append("")
        lines.append("📊 群友战绩")
    for p in daily["players"]:
        accuracy = f" 投票准确{p['vote_accuracy']}%" if p["vote_accuracy"] is not None else ""
        lines.append(f"{p['rank']}. {p['nickname']} {p['matches']}场{p['wins']}胜 胜率{p['win_rate']}% "
                     f"击杀{p['kills']}{accuracy}")
    if daily["highlights"]:
        lines.append("")
        lines.append("✨ 高光时刻")
        lines.extend(f"{h['time']} {h['nickname']}（{h['role']}）{h['text']}" for h in daily["highlights"][:8])
    return "\n".join(lines)
