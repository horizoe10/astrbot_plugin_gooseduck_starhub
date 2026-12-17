"""Turn a gaggle.fun match timeline into a display-ready view, and that view into chat text."""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from pathlib import Path

from . import gamedata as gd
from .skills import skill_badge

MEETING_TYPES = {"Report": "报告尸体", "Emergency": "紧急会议"}
TEAM_ORDER = [gd.GOOSE, gd.DUCK, gd.NEUTRAL]
WEEKDAYS = "一二三四五六日"
# end-of-game timeline events that explain how the game was won
WIN_REASONS = {500: "SABOTAGE_SUCCESSFUL", 501: "TASK_VICTORY", 502: "SURVIVALIST_SURVIVED", 503: "SURVIVED_HUNT",
               504: "SURVIVED_HUNT"}
# Chinese tally marks: one 正 per five votes, then 一 丅 下 止 for the remaining one to four
TALLY_REST = ["", "一", "丅", "下", "止"]
# highlight tags, most notable first. A player card shows its first two.
TAG_ORDER = ["刀王", "神枪手", "破局神探", "自导自演", "痛击队友", "全票公敌", "冤投", "首刀", "天降横祸", "全勤劳模",
             "话事人", "死里逃生", "漏网之鱼", "躺赢", "慈悲为怀", "神秘失踪"]
# MVP acceptance lines: 10 per role (by its enum name), with per-faction lines for roles that have none
QUOTES = json.loads(Path(__file__).with_name("quotes.json").read_text("utf-8"))
# what a goose's play is worth when the geese win and their MVP is picked: killing a player who is not a goose,
# killing a goose, a correct vote, a finished task
GOOSE_MVP_WEIGHTS = {"good_kills": 3, "bad_kills": -3, "correct_votes": 2, "tasks": 1}
# how a neutral role wins, in the words of the official result page (keys of the site's GENERAL strings)
NEUTRAL_WIN_REASONS = {3: "WAS_VOTED_OUT", gd.DUELING_DODO_ROLE: "WAS_VOTED_OUT", 14: "SURVIVED", 15: "SURVIVED",
                       16: "ATE_ENOUGH", 21: "INFECTED_ALL_LIVING_PLAYERS", 24: "SURVIVED", 57: "SURVIVED",
                       96: "SURVIVED", 106: "SURVIVED", 113: "MAGPIE_GUESSED_ENOUGH_ROLES"}


def local_time(ms: int | None, fmt: str = "%m-%d %H:%M") -> str:
    return time.strftime(fmt, time.localtime(ms / 1000)) if ms else "-"


def duration(start_ms: int | None, end_ms: int | None) -> str:
    if not start_ms or not end_ms:
        return "-"
    seconds = max(0, int((end_ms - start_ms) / 1000))
    return f"{seconds // 60}:{seconds % 60:02d}"


def tally(count: int) -> str:
    return "正" * (count // 5) + TALLY_REST[count % 5]


def _is_spectator(player: dict) -> bool:
    return player.get("role") == gd.SPECTATOR_ROLE or player.get("faction") == gd.SPECTATOR_FACTION


def _meeting(info: dict | None, ref, bank: Counter) -> dict | None:
    if not info:
        return None
    result = info.get("result") or "skip"
    starter = ref(info["starter"]) if info.get("starter") else None
    # The dashboard records one target per voter, without the Coroner's vote weight.
    if info.get("type") == "Report" and starter and starter["role_id"] == gd.CORONER_ROLE:
        bank[starter["uid"]] += 1
    ballots: dict[str, list[dict]] = {}
    counts = Counter()
    for voter, target in (info.get("votes") or {}).items():
        person = ref(voter)
        bonus = bank.pop(voter, 0) if target and target != "skip" else 0
        ballots.setdefault(target, []).append({**person, "bonus": bonus})
        counts[target] += 1 + bonus
    votes = [{"target": None if target == "skip" else ref(target), "voters": voters, "count": counts[target],
              "tally": tally(counts[target])}
             for target, voters in sorted(ballots.items(), key=lambda kv: (kv[0] == "skip", -counts[kv[0]]))]
    ejected = None if result in ("skip", "tie") else ref(result)
    if result == "skip":
        result_text = gd.general("NO_ONE_VOTED_OUT")
    elif result == "tie":
        result_text = gd.general("VOTE_TIED")
    else:
        result_text = f"{ejected['nickname']}（{ejected['role']}） {gd.general('WAS_VOTED_OUT')}"
    return {
        "kind": MEETING_TYPES.get(info.get("type"), info.get("type") or "会议"),
        "kind_key": info.get("type") or "",
        "starter": starter,
        "saved_votes": bank.get(starter["uid"], 0) if starter and info.get("type") == "Report" else 0,
        "outcome": result if result in ("skip", "tie") else "voted",
        "ejected": ejected,
        "ejected_votes": counts[result] if ejected else 0,
        "result": result_text,
        "votes": votes,
        "note": "",
    }


def tag_phrases(p: dict, self_report_round: int = 0) -> str:
    """What the player's highlight tags say, for a match player or a daily report record.

    self_report_round is the round the player reported their own kill in, when known. Tags that describe the same
    exit are told once."""
    tags = p["tags"]
    death_round = p.get("death_round", 0)
    exit_told = any(tag in tags for tag in ("全票公敌", "冤投", "首刀", "天降横祸"))
    if self_report_round:
        voted_now = p.get("status") == "voted" and death_round == self_report_round
        self_report = f"第{self_report_round}轮自导自演" + ("，反手把自己送了出去" if voted_now else "，杀完人自己拉响警报")
    else:
        self_report = "杀完人自己拉响警报"
    phrases = {
        "刀王": f"全场连斩{p['kills']}人",
        "神枪手": "精准开枪带走坏人",
        "破局神探": f"稳稳投对{p['correct_votes']}票",
        "自导自演": self_report,
        "痛击队友": "一刀误伤了自己人",
        "全票公敌": f"第{death_round}轮遭全场集火" + ("，含冤出局" if "冤投" in tags else "出局"),
        "冤投": f"第{death_round}轮含冤出局",
        "首刀": f"第{death_round}轮惨遭首刀",
        "天降横祸": f"第{death_round}轮葬身地形机关",
        "全勤劳模": f"埋头完成了{p.get('tasks', 0)}个任务",
        "话事人": f"全场主导了{p.get('meetings', 0)}次会议",
        "死里逃生": "屡遭怀疑却一路活到终局",
        "漏网之鱼": "鸭阵营落败，自己全身而退",
        "躺赢": "最终顺利躺赢" if exit_told else "第1轮就退场，最终顺利躺赢",
        "慈悲为怀": "全程一刀未出" if p.get("status") == "alive" else f"撑到第{death_round}轮仍一刀未出",
        "神秘失踪": "中途信号失联",
    }
    if "全票公敌" in tags:
        del phrases["冤投"]
    return "，".join(phrases[tag] for tag in tags if tag in phrases)


def _highlight_text(p: dict, self_report_round: int) -> str:
    return f"{p['role']}{p['nickname']}" + tag_phrases(p, self_report_round)


def mvp_quote(match_id: str, player: dict) -> str:
    """The MVP's acceptance line, picked from the role's lines (else the faction's) so a match always gets the same."""
    lines = QUOTES["roles"].get(gd.role_key(player["role_id"])) or \
        QUOTES["factions"].get(str(player["faction"])) or QUOTES["factions"]["0"]
    digest = hashlib.md5(f"{match_id}:{player['uid']}".encode()).digest()
    return lines[digest[0] % len(lines)]


def _round_story(rnd: dict) -> str:
    sentences = []
    deaths = [e for e in rnd["events"] if e["kind"] in ("kill", "env")]
    if deaths:
        sentences.append("，".join(_story_death(e) for e in deaths))
    meeting = rnd["meeting"]
    if meeting:
        starter = meeting["starter"]["nickname"] if meeting["starter"] else "有人"
        opener = f"{starter}报告尸体" if meeting["kind_key"] == "Report" else f"{starter}召开紧急会议"
        if meeting["ejected"]:
            ejected = meeting["ejected"]
            if meeting["starter"] and meeting["starter"]["uid"] == ejected["uid"]:
                outcome = f"随后自己以{meeting['ejected_votes']}票被投出"
            else:
                outcome = f"{ejected['role']}{ejected['nickname']}以{meeting['ejected_votes']}票被投出"
        elif meeting["outcome"] == "tie":
            outcome = "投票打平，无人出局"
        else:
            outcome = "多数人弃票，无人出局"
        sentences.append(f"{opener}，{outcome}")
    if not sentences:
        return f"第{rnd['index']}轮风平浪静。"
    return f"第{rnd['index']}轮，" + "。".join(sentences) + "。"


def _are_lovers(winners: list[dict]) -> bool:
    return bool(winners) and all(p["role_id"] in gd.LOVER_ROLES for p in winners)


def _story_death(event: dict) -> str:
    victim = f"{event['target']['role']}{event['target']['nickname']}"
    if event["kind"] == "env":
        return f"{victim}遭遇地形杀（{event['label']}）"
    return f"{event['actor']['role']}{event['actor']['nickname']}击杀了{victim}"


def _settle_shared_roles(players: list[dict]) -> None:
    """Correct the recorded winners of the two roles that come in pairs.

    Dueling dodos: when they win, only the one voted out last has won.
    Lovers: when nobody but lovers won, they won as a pair, so both lovers are winners."""
    dodos = [p for p in players if p["role_id"] == gd.DUELING_DODO_ROLE]
    voted_out = [p for p in dodos if p["status"] == "voted"]
    if voted_out and any(p["win"] for p in dodos):
        last = max(voted_out, key=lambda p: p["death_round"])
        for p in dodos:
            p["win"] = p is last
    if _are_lovers([p for p in players if p["win"]]):
        for p in players:
            p["win"] = p["role_id"] in gd.LOVER_ROLES


def _neutral_label(winners: list[dict]) -> str:
    """What the winning side is called when it is neither the geese nor the ducks."""
    if _are_lovers(winners):
        return "恋人"
    roles = {p["role"] for p in winners}
    if len(roles) == 1:
        return roles.pop()
    return "中立" if all(p["faction"] == gd.NEUTRAL for p in winners) else f"{len(winners)}人"


def _goose_score(p: dict) -> int:
    return sum(p[stat] * weight for stat, weight in GOOSE_MVP_WEIGHTS.items())


def _stat(label: str, value) -> dict:
    return {"label": label, "value": value}


def _mvps(side: int, winners: list[dict]) -> list[dict]:
    """The match MVPs, always winners. Each carries the reason ("basis") and the three numbers shown with it ("stats").

    Geese win: the goose alive at the end with the best overall play, scored by GOOSE_MVP_WEIGHTS (any winning goose
    if none survived). Ducks win: the duck with the most kills. Otherwise the winning neutral; lovers win as a pair,
    so both are MVPs. Ties go to whoever stayed in the game longer, then to whoever called more meetings."""
    if not winners:
        return []

    def usual_stats(p: dict) -> list[dict]:
        return [_stat("正确投票", p["correct_votes"]), _stat("击杀", p["kills"]), _stat("存活时长", p["survived"])]

    def tie_break(p: dict) -> tuple:
        return p["survived_ms"], p["meetings"]

    if side == gd.GOOSE:
        geese = [p for p in winners if p["faction"] == gd.GOOSE] or winners
        finalists = [p for p in geese if p["alive"]] or geese
        best = max(finalists, key=lambda p: (_goose_score(p), *tie_break(p)))
        if _goose_score(best) > 0:
            basis = "综合表现最佳"
        else:
            basis = "存活到最后" if best["alive"] else "胜方存活最久"
        stats = [_stat("正确投票", best["correct_votes"]), _stat("正确开刀", best["good_kills"]),
                 _stat("完成任务", best["tasks"])]
        return [{**best, "basis": basis, "score": _goose_score(best), "stats": stats}]
    if side == gd.DUCK:
        best = max(winners, key=lambda p: (p["kills"], *tie_break(p)))
        return [{**best, "basis": "击杀最多" if best["kills"] else "胜方存活最久", "stats": usual_stats(best)}]
    if _are_lovers(winners):
        return [{**p, "basis": "恋人获胜", "stats": usual_stats(p)} for p in winners]
    best = max(winners, key=lambda p: (p["kills"], *tie_break(p)))
    return [{**best, "basis": "中立获胜", "stats": usual_stats(best)}]


def parse_match(raw: dict, highlight_uids=()) -> dict:
    highlight_uids = set(highlight_uids)
    everyone = raw.get("playerData") or {}
    players = {uid: p for uid, p in everyone.items() if not _is_spectator(p)}

    def ref(uid: str) -> dict:
        p = everyone.get(uid) or {}
        return {"uid": uid, "nickname": p.get("nickname") or "?", "role_id": p.get("role", 0),
                "role": gd.role_name(p["role"]) if "role" in p else "?", "faction": p.get("faction", 0)}

    def who(uid: str) -> str:
        return f"{ref(uid)['nickname']}（{ref(uid)['role']}）" if uid in everyone else "?"

    rounds, deaths, self_reports, first_victim = [], {}, {}, None
    vote_bank = Counter()
    swarmed = set()  # voted out by at least two thirds of the ballots, four or more votes
    good_kills, bad_kills = Counter(), Counter()  # a goose's kills on non-geese and on fellow geese
    votes_received = Counter()
    for index, rnd in enumerate(raw.get("rounds") or [], 1):
        # events: everything that happened before the meeting, in order, as {kind, actor, target, label} where kind is
        # "kill" (one player killing another), "env" (a death to the map) or "skill" (anything else).
        # kills and others are the same happenings as the older cards read them: kill pairs and plain sentences.
        kills, events, others = [], [], []
        for ev in rnd.get("timeline") or []:
            kind, uid, target = ev.get("type"), ev.get("uid") or "", ev.get("targetId") or ""
            if kind in (gd.EVENT_WON, gd.EVENT_LOST, gd.EVENT_VOTED_OUT) or kind in WIN_REASONS:
                continue
            if kind == gd.EVENT_KILLED:
                kills.append({"killer": ref(uid), "victim": ref(target)})
                actor = ref(uid)
                label, color = skill_badge(kind, actor)
                events.append({"kind": "kill", "actor": actor, "target": ref(target), "label": label, "color": color})
                deaths.setdefault(target, ("killed", index))
                first_victim = first_victim or target
                if ref(uid)["faction"] == gd.GOOSE:
                    (bad_kills if ref(target)["faction"] == gd.GOOSE else good_kills)[uid] += 1
            elif kind in gd.ENVIRONMENT_DEATHS:
                # hellfire records only the victim, as targetId. A record with both ids would name who caused it.
                victim = target or uid
                events.append({"kind": "env", "actor": ref(uid) if target and uid else None, "target": ref(victim),
                               "label": gd.event_name(kind)})
                deaths.setdefault(victim, ("env", index))
            else:
                actor = ref(uid) if uid else None
                label, color = skill_badge(kind, actor)
                events.append({"kind": "skill", "color": color, "actor": actor,
                               "target": ref(target) if target else None, "label": label})
                others.append(" ".join(x for x in (who(uid), label, who(target) if target else "") if x))
        meeting = _meeting(rnd.get("meetingInfo"), ref, vote_bank)
        if meeting:
            starter_uid = meeting["starter"]["uid"] if meeting["starter"] else ""
            if meeting["kind_key"] == "Report" and starter_uid in {k["killer"]["uid"] for k in kills}:
                self_reports.setdefault(starter_uid, index)
            ejected = meeting["ejected"]
            if ejected:
                deaths.setdefault(ejected["uid"], ("voted", index))
                ballots = sum(vote["count"] for vote in meeting["votes"])
                # nearly the whole table voted the same way: at least 4 votes and 80% of all ballots, skips included
                if meeting["ejected_votes"] >= 4 and meeting["ejected_votes"] * 5 >= ballots * 4:
                    swarmed.add(ejected["uid"])
            for vote in meeting["votes"]:
                if vote["target"]:
                    votes_received[vote["target"]["uid"]] += vote["count"]
            if ejected and ejected["uid"] == starter_uid and self_reports.get(starter_uid) == index:
                meeting["note"] = "贼喊捉贼"
            elif ejected and ejected["faction"] == gd.GOOSE:
                meeting["note"] = "冤案"
            elif ejected and ejected["faction"] == gd.DUCK:
                meeting["note"] = "真凶落网"
        rounds.append({"index": index, "kills": kills, "events": events, "others": others, "meeting": meeting})

    max_kills = max((p.get("kills", 0) for p in players.values()), default=0)
    max_tasks = max((p.get("tasks", 0) for p in players.values()), default=0)
    max_correct = max((p.get("correctVotes", 0) for p in players.values()), default=0)
    max_meetings = max((p.get("discussions", 0) for p in players.values()), default=0)
    # a sharp eye only counts when one or two geese stand out, not when half the table voted the same way
    sharp_eyes = [uid for uid, p in players.items()
                  if p.get("faction") == gd.GOOSE and max_correct >= 2 and p.get("correctVotes", 0) == max_correct]
    start_ms, end_ms = raw.get("startAt") or 0, raw.get("endAt") or 0
    teams: dict[int, list[dict]] = {}
    for uid, p in players.items():
        cause, death_round = deaths.get(uid, ("", 0))
        if not p.get("isGhost") and not p.get("disconnected"):
            status, fate = "alive", "存活"
        elif cause == "killed":
            status, fate = "killed", f"第{death_round}轮被杀"
        elif cause == "voted":
            status, fate = "voted", f"第{death_round}轮被投出"
        elif cause == "env":
            status, fate = "env", f"第{death_round}轮地形杀"
        elif p.get("disconnected"):
            status, fate = "left", "掉线"
        else:
            status, fate = "out", "已出局"
        is_goose, is_duck = p.get("faction") == gd.GOOSE, p.get("faction") == gd.DUCK
        rules = {
            "刀王": max_kills >= 2 and p.get("kills", 0) == max_kills,
            "神枪手": is_goose and good_kills[uid] > 0,
            "破局神探": uid in sharp_eyes and len(sharp_eyes) <= 2,
            "自导自演": uid in self_reports,
            "痛击队友": is_goose and bad_kills[uid] > 0,
            "全票公敌": uid in swarmed,
            "冤投": status == "voted" and is_goose,
            "首刀": uid == first_victim,
            "天降横祸": status == "env",
            "全勤劳模": max_tasks >= 3 and p.get("tasks", 0) == max_tasks,
            "话事人": max_meetings >= 2 and p.get("discussions", 0) == max_meetings,
            "死里逃生": status == "alive" and votes_received[uid] >= 2,
            "慈悲为怀": is_duck and not p.get("kills", 0) and (status == "alive" or death_round >= 3),
            "神秘失踪": bool(p.get("disconnected")),
        }
        tags = [tag for tag, earned in rules.items() if earned]
        # how long the player stayed in the game: deadAt for anyone who went out, the end of the match otherwise
        out_at = end_ms if status == "alive" else p.get("deadAt") or 0
        teams.setdefault(p.get("faction", 0), []).append({
            **ref(uid),
            "win": bool(p.get("win")),
            "kills": p.get("kills", 0),
            "good_kills": good_kills[uid],
            "bad_kills": bad_kills[uid],
            "correct_votes": p.get("correctVotes", 0),
            "tasks": p.get("tasks", 0),
            "top_tasks": max_tasks > 0 and p.get("tasks", 0) == max_tasks,
            "meetings": p.get("discussions", 0),
            "turns": p.get("turnsSurvived", 0),
            "survived": duration(start_ms, out_at),
            "survived_ms": max(0, out_at - start_ms) if out_at else 0,
            "survived_pct": round(100 * (out_at - start_ms) / (end_ms - start_ms)) if out_at and end_ms > start_ms else 0,
            "status": status,
            "fate": fate,
            "death_round": death_round,
            "alive": status == "alive",
            "highlight": uid in highlight_uids,
            "tags": tags,
        })
    team_ids = [f for f in TEAM_ORDER if f in teams] + sorted(f for f in teams if f not in TEAM_ORDER)
    everyone_view = [p for f in team_ids for p in teams[f]]
    _settle_shared_roles(everyone_view)
    ducks_lost = not any(p["win"] for p in everyone_view if p["faction"] == gd.DUCK)
    for p in everyone_view:
        # these two depend on who won, which is only settled now
        if p["faction"] == gd.DUCK and p["alive"] and ducks_lost:
            p["tags"].append("漏网之鱼")
        if p["win"] and not p["alive"] and p["death_round"] == 1:
            p["tags"].append("躺赢")
        p["tags"].sort(key=TAG_ORDER.index)
    winners = [p for p in everyone_view if p["win"]]
    # the record names the winning side by a role id: 1 for the geese, 2 for the ducks, else the neutral role that won.
    # Lovers are a side of their own whatever the record says.
    winning = raw.get("winningFaction", 0)
    if winning in (gd.GOOSE, gd.DUCK) and not _are_lovers(winners):
        side = winning
    else:
        side = gd.NEUTRAL if winners else 0
    # geese and ducks win as a team; neutrals each have their own goal, so their header shows a win only if all won
    team_list = [{"faction": f, "name": gd.faction_name(f), "players": teams[f],
                  "win": f == side if f in (gd.GOOSE, gd.DUCK) else all(p["win"] for p in teams[f])}
                 for f in team_ids]

    if side in (gd.GOOSE, gd.DUCK):
        label = gd.faction_name(side)
        winner_title = winner_text = f"{label}阵营胜利"
    elif winners:
        label = _neutral_label(winners)
        winner_title = f"{label}胜利"
        winner_text = "、".join(f"{p['nickname']}（{p['role']}）" for p in winners) + " 胜利"
    else:
        label, winner_title, winner_text = "", "无人胜利", "无人胜利"
    winner_short = f"{label}胜" if label else "无胜者"
    rounds_raw = raw.get("rounds") or []
    final_events = [ev.get("type") for ev in (rounds_raw[-1].get("timeline") or [])] if rounds_raw else []
    reason_keys = [WIN_REASONS[t] for t in final_events if t in WIN_REASONS]
    if reason_keys:
        reason = gd.general(reason_keys[0])
    elif side == gd.GOOSE:
        reason = gd.general("ELIMINATED").format(geese="鹅们", ducks="鸭们")
    elif side == gd.DUCK:
        reason = "鸭们人数占优"
    elif winners and winners[0]["role_id"] in NEUTRAL_WIN_REASONS:
        reason = label + gd.general(NEUTRAL_WIN_REASONS[winners[0]["role_id"]]).removeprefix(label)
    else:
        reason = ""

    mvps = _mvps(side, winners)
    for mvp in mvps:
        mvp["quote"] = mvp_quote(raw.get("matchId") or "", mvp)
    mvp_uids = {m["uid"] for m in mvps}
    tagged = sorted(
        (p for p in everyone_view if p["tags"] and p["uid"] not in mvp_uids),
        key=lambda p: (TAG_ORDER.index(p["tags"][0]), -len(p["tags"])),
    )[:3]
    highlights = []
    for p in tagged:
        caption = {"刀王": f"击杀 {p['kills']} 人", "神枪手": f"正确开刀 {p['good_kills']} 次",
                   "破局神探": f"投对 {p['correct_votes']} 票"}.get(p["tags"][0])
        highlights.append({"player": p, "text": _highlight_text(p, self_reports.get(p["uid"], 0)),
                           "caption": caption or tag_phrases({**p, "tags": p["tags"][:1]})})
    start = time.localtime((raw.get("startAt") or 0) / 1000)

    return {
        "match_id": raw.get("matchId") or "",
        "mode": gd.mode_name(raw.get("mode", 255)),
        "mode_id": raw.get("mode", 255),
        "mode_icon": gd.mode_icon_name(raw.get("mode", 255)),
        "map": gd.map_name(raw.get("map", 255)),
        "map_id": raw.get("map", 255),
        "player_count": len(players),
        "duration": duration(raw.get("startAt"), raw.get("endAt")),
        "start_at": start_ms,
        "end_at": end_ms,
        "date": local_time(raw.get("startAt")),
        "day": local_time(raw.get("startAt"), "%Y-%m-%d"),
        "date_cn": time.strftime("%Y年%m月%d日", start) + f" 星期{WEEKDAYS[start.tm_wday]}",
        "winning_faction": side,
        "winner_title": winner_title,
        "winner_text": winner_text,
        "winner_short": winner_short,
        "winner_count": len(winners),
        "reason": reason,
        "headline": (reason or winner_text) + "！",
        "teams": team_list,
        "rounds": rounds,
        "story": [_round_story(rnd) for rnd in rounds] + ([f"最终，{reason}。"] if reason else []),
        "highlights": highlights,
        "highlighted": [p for p in everyone_view if p["highlight"]],
        "mvps": mvps,
        "mvp": mvps[0] if mvps else None,
        "kill_count": sum(len(rnd["kills"]) for rnd in rounds),
        "env_death_count": sum(e["kind"] == "env" for rnd in rounds for e in rnd["events"]),
    }


def match_text(view: dict) -> str:
    mvp_uids = {mvp["uid"] for mvp in view["mvps"]}
    lines = [
        f"🦢 鹅鸭杀对局 {view['match_id']}",
        f"{view['mode']}｜{view['map']}｜{view['player_count']}人｜{view['duration']}｜{view['date']}",
        f"🏆 {view['winner_text']}" + (f" · {view['reason']}" if view["reason"] else ""),
    ]
    for mvp in view["mvps"]:
        lines.append(f"🏅 本局MVP：{mvp['nickname']}（{mvp['role']}）｜{mvp['basis']}｜"
                     + " ".join(f"{s['label']}{s['value']}" for s in mvp["stats"]))
        lines.append(f"💬 获奖感言：「{mvp['quote']}」")
    for team in view["teams"]:
        lines.append("")
        lines.append(f"【{team['name']}】{len(team['players'])}人" + ("　胜" if team["win"] else ""))
        for p in team["players"]:
            medal = "🏅" if p["uid"] in mvp_uids else ""
            most_tasks = "⭐" if p["top_tasks"] else ""
            tags = "　" + "·".join(p["tags"]) if p["tags"] else ""
            lines.append(f"{'✅' if p['win'] else '❌'}{medal}{p['nickname']}　{p['role']}　"
                         f"票{p['correct_votes']} 杀{p['kills']} 任务{p['tasks']}{most_tasks} 存活{p['survived']}　"
                         f"{p['fate']}{tags}")
    if view["rounds"]:
        lines.append("")
        lines.append("📜 对局过程")
    for rnd in view["rounds"]:
        lines.append(f"第{rnd['index']}轮")
        for e in rnd["events"]:
            actor = f"{e['actor']['nickname']}（{e['actor']['role']}）" if e["actor"] else ""
            target = f"{e['target']['nickname']}（{e['target']['role']}）" if e["target"] else ""
            if e["kind"] == "env":
                lines.append(f"· 🔥 地形杀 {target}｜{e['label']}")
            else:
                lines.append("· " + " ".join(part for part in (actor, e["label"], target) if part))
        meeting = rnd["meeting"]
        if meeting:
            starter = meeting["starter"]["nickname"] if meeting["starter"] else "?"
            lines.append(f"· 📣 {meeting['kind']}·{starter}发起 → {meeting['result']}")
            if meeting["saved_votes"]:
                lines.append(f"· 验尸官报尸，累计保留 {meeting['saved_votes']} 票")
            for vote in meeting["votes"]:
                for voter in vote["voters"]:
                    if voter["bonus"]:
                        lines.append(f"· 验尸官 {voter['nickname']} → {vote['target']['nickname']} +{voter['bonus']} 票")
    return "\n".join(lines)


def stats_text(nickname: str, body: dict, matches: list[dict]) -> str:
    """The dashboard's summary numbers plus a numbered list of recent matches."""
    def num(key: str, suffix: str = "") -> str:
        value = body.get(key)
        return f"{round(value, 1):g}{suffix}" if isinstance(value, (int, float)) else "-"

    lines = [
        f"📊 {nickname} 的鹅鸭杀战绩",
        f"等级 {num('playerLv')}｜场次 {num('totalGamePlayed')}｜胜率 {num('winRate', '%')}",
        f"投票准确率 {num('votingAccuracy', '%')}｜场均击杀 {num('kills')}｜场均存活 {num('turnsSurvived')}轮",
    ]
    breakdown = body.get("rolesBreakdown") or {}
    parts = [f"{label} {v.get('timesPlayed', 0)}场 胜率{round(v.get('winRate', 0) or 0):g}%"
             for key, label in (("goose", "鹅"), ("duck", "鸭"), ("neutral", "中立"))
             if isinstance(v := breakdown.get(key), dict)]
    if parts:
        lines.append("｜".join(parts))
    if matches:
        lines.append("")
        lines.append("最近对局：")
    for i, m in enumerate(matches, 1):
        spectator = m.get("role") == gd.SPECTATOR_ROLE
        result = "👀" if spectator else ("✅" if m.get("win") else "❌")
        lines.append(f"{i}. {result} {local_time(m.get('startAt'))} {gd.mode_name(m.get('mode', 255))} "
                     f"{gd.map_name(m.get('map', 255))} {gd.role_name(m.get('role', 0))} 杀{m.get('kills', 0)}")
    if matches:
        lines.append("")
        lines.append("发送 /鹅鸭杀 对局 序号 查看详情")
    return "\n".join(lines)

