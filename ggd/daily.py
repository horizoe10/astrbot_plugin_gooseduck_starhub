"""Aggregate one day of the bound players' matches into a display-ready daily report view."""

from __future__ import annotations

import time
from collections import Counter

from . import gamedata as gd
from .match import WEEKDAYS, duration, local_time, tag_phrases

FACTIONS = [(gd.GOOSE, "goose"), (gd.DUCK, "duck"), (gd.NEUTRAL, "neutral")]
PODIUM_SIZE = 3
# key, title, what is ranked, the player's value, how it reads, the least value that places,
# the fewest matches a player needs for a rate to count
AWARDS = [
    ("mvp", "今日MVP", "综合战绩", lambda p: p["score"], lambda p: f"{p['matches']}战{p['wins']}胜", 1, 1),
    ("kills", "刀王", "单日击杀", lambda p: p["kills"], lambda p: f"{p['kills']}刀", 3, 1),
    ("streak", "连胜王", "最长连胜", lambda p: p["best_streak"], lambda p: f"{p['best_streak']}连胜", 3, 1),
    ("votes", "神投手", "投票准确率", lambda p: p["vote_accuracy"] or 0, lambda p: f"{p['vote_accuracy']}%", 60, 3),
    ("survival", "苟王", "存活率", lambda p: p["survival_rate"], lambda p: f"{p['survival_rate']}%", 50, 3),
    ("wronged", "最冤", "被冤投次数", lambda p: p["tag_counts"].get("冤投", 0),
     lambda p: f"{p['tag_counts'].get('冤投', 0)}次", 1, 1),
]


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
                "tasks": p["tasks"], "meetings": p["meetings"],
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
    """The day's awards, each with up to three placed players ("podium"), best first.

    players come ranked by the MVP score, so equal values keep that order. "player" and "value" repeat the
    winner's entry."""
    awards = []
    for key, title, ranked_by, value, value_text, minimum, min_matches in AWARDS:
        eligible = [p for p in players if p["matches"] >= min_matches and value(p) >= minimum]
        podium = [{"player": p, "value": value_text(p)}
                  for p in sorted(eligible, key=value, reverse=True)[:PODIUM_SIZE]]
        if podium:
            awards.append({"key": key, "title": title, "ranked_by": ranked_by, "podium": podium,
                           "player": podium[0]["player"], "value": podium[0]["value"]})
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
                   "text": tag_phrases(r) or "、".join(r["tags"])}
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
    side_wins = Counter(m["winning_faction"] for m in match_list)
    best_count = max((side_wins[f] for f, _ in FACTIONS), default=0)
    leaders = [gd.faction_name(f) for f, _ in FACTIONS if side_wins[f] == best_count]
    summary = "、".join(leaders) + ("各胜" if len(leaders) > 1 else "阵营拿下") + f" {best_count} 场"
    # Spread the ten featured plays over the day, keeping time order.
    featured = highlights
    if len(highlights) > 10:
        featured = [highlights[round(i * (len(highlights) - 1) / 9)] for i in range(10)]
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
        "headline": f"{awards[0]['player']['nickname']}{awards[0]['value']}，拿下今日MVP" if awards else "今天没有对局",
        "highlights": highlights,
        "feature_log": featured,
        "side_wins": side_wins,
        "summary": summary if best_count else "暂无胜方",
        "minutes": sum(m["duration_ms"] for m in match_list) // 60000,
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
        for a in daily["awards"]:
            podium = " · ".join(f"{'🥇🥈🥉'[i]}{place['player']['nickname']} {place['value']}"
                                for i, place in enumerate(a["podium"]))
            lines.append(f"🏅 {a['title']}（{a['ranked_by']}）：{podium}")
    if daily["highlights"]:
        lines.append("")
        lines.append("✨ 高光时刻")
        lines.extend(f"{h['time']} {h['nickname']}（{h['role']}）{h['text']}" for h in daily["highlights"][:8])
    return "\n".join(lines)
