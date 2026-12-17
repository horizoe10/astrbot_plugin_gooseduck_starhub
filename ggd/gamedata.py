"""Enums and Chinese names taken from the official gaggle.fun web app (see gamedata.json)."""

from __future__ import annotations

import json
import re
from pathlib import Path

_DATA = json.loads(Path(__file__).with_name("gamedata.json").read_text("utf-8"))
_CN = _DATA["cn"]

GOOSE, DUCK, NEUTRAL, SPECTATOR_FACTION = 1, 2, 3, 12
SPECTATOR_ROLE = 47
DUELING_DODO_ROLE = 34
CORONER_ROLE = 101
LOVER_ROLES = {14, 15}  # 恋人鸭, 恋人鹅
EVENT_WON, EVENT_LOST, EVENT_KILLED, EVENT_VOTED_OUT = 0, 1, 2, 3
# deaths caused by the map itself (airlocks, the chandelier, Godzilla, hellfire ...) instead of a role's kill
ENVIRONMENT_DEATHS = {*range(2000, 2017), 2022, 2023, 2037, 2047, 2048, 2049}

# 0 is the site's "None": the player's faction was not recorded
FACTION_CN = {0: "未知", GOOSE: "鹅", DUCK: "鸭", NEUTRAL: "中立"}
# file names of assets/images/ggd/mode-icons/mode-<name>.png, as picked by the site
MODE_ICONS = {0: "classic", 1: "gh", 2: "dad", 3: "tot", 5: "draft", 6: "tlc", 8: "corruption", 9: "task_race", 10: "hns"}
# map id -> splash art name in the game's menu_splash bundle (splash_<name>), used as the map poster
MAP_SPLASH = {0: "goosechapel", 1: "mallardmanor", 2: "nexuscolony", 3: "blackswan", 4: "mothergoose", 5: "lounge",
              6: "jungletemple", 7: "basement", 8: "ancientsands", 9: "bloodhaven", 10: "eagletonsprings",
              11: "carnival", 12: "godzilla", 13: "mallardupstairs"}


def role_key(role_id: int) -> str:
    return _DATA["roles"].get(str(role_id), "")


def role_name(role_id: int) -> str:
    """Same lookup as the site: ROLES.<ENUM>, then the name without its game-mode prefix."""
    key = role_key(role_id)
    if not key:
        return f"角色{role_id}"
    names = _CN["roles"]
    if key.upper() in names:
        return names[key.upper()]
    for prefix in _DATA["modePrefixes"]:
        if key.startswith(prefix):
            short = key[len(prefix):]
            return names.get(short.upper(), short)
    return key


def role_icon_names(role_id: int) -> list[str]:
    """File names tried by the site under assets/images/ggd/role-icons/."""
    key = role_key(role_id) or "Empty"
    spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", key)
    names = list(dict.fromkeys([spaced, key]))
    return [f"{n}.png" for n in names] + [f"{n}-64x64.png" for n in names]


def map_name(map_id: int) -> str:
    key = _DATA["maps"].get(str(map_id), "")
    return _CN["maps"].get(key.upper(), key or "-")


def mode_name(mode_id: int) -> str:
    key = _DATA["modes"].get(str(mode_id), "")
    return _CN["modes"].get(key.upper(), key or "-")


def mode_icon_name(mode_id: int) -> str:
    return f"mode-{MODE_ICONS.get(mode_id, 'classic')}.png"


def event_name(event_type: int) -> str:
    key = _DATA["events"].get(str(event_type), "")
    if not key:
        return f"事件{event_type}"
    return _CN["events"].get(key.upper(), key.split("_", 1)[-1].replace("_", " "))


def faction_name(faction_id: int) -> str:
    return FACTION_CN.get(faction_id) or _DATA["factions"].get(str(faction_id), "未知")


def general(key: str) -> str:
    return _CN["general"].get(key, key)
