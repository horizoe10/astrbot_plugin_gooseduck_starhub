"""Persistent plugin state: bound accounts, per-session subscriptions and the push queue."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

SEEN_LIMIT = 300
PUSHED_LIMIT = 200
PENDING_LIMIT = 10
PENDING_MAX_AGE = 24 * 3600
RECORD_MAX_AGE_MS = 8 * 24 * 3600 * 1000


class Store:
    """accounts: uid -> {alias, nickname, refresh_token, owner, seen, expired}
    subs: umo -> [uid]; pending: umo -> [{match_id, uids, at}]; pushed: umo -> [match_id]
    records: match_id -> {uid: daily report record}; daily_last: start (ms) of the last day whose report went out.
    A pending item's match_id is "daily:<day start ms>" for a queued daily report."""

    def __init__(self, path: Path):
        self.path = path
        self.data = {"accounts": {}, "subs": {}, "pending": {}, "pushed": {}, "records": {}, "daily_last": 0}
        if path.exists():
            self.data.update(json.loads(path.read_text("utf-8")))

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
        os.replace(tmp, self.path)

    @property
    def accounts(self) -> dict[str, dict]:
        return self.data["accounts"]

    def find_account(self, name: str) -> tuple[str, dict] | None:
        """By alias, in-game nickname or uid (case-insensitive)."""
        wanted = name.strip().lower()
        for uid, acc in self.accounts.items():
            if wanted in (uid.lower(), str(acc.get("alias", "")).lower(), str(acc.get("nickname", "")).lower()):
                return uid, acc
        return None

    def remove_account(self, uid: str) -> None:
        self.accounts.pop(uid, None)
        for umo in list(self.data["subs"]):
            self.unsubscribe(umo, uid)

    # ------------------------------------------------------------ subscriptions
    def subscribed(self, umo: str) -> list[str]:
        return self.data["subs"].get(umo, [])

    def subscribe(self, umo: str, uid: str) -> bool:
        uids = self.data["subs"].setdefault(umo, [])
        if uid in uids:
            return False
        uids.append(uid)
        return True

    def unsubscribe(self, umo: str, uid: str) -> bool:
        uids = self.data["subs"].get(umo, [])
        if uid not in uids:
            return False
        uids.remove(uid)
        if not uids:
            del self.data["subs"][umo]
            if umo in self.data.get("qq_groups", []):
                self.data["qq_groups"].remove(umo)
        return True

    def watched_uids(self) -> set[str]:
        return {uid for uids in self.data["subs"].values() for uid in uids}

    def sessions_for(self, uids: set[str]) -> dict[str, set[str]]:
        """Sessions subscribed to any of the accounts, with the accounts each one follows."""
        return {umo: uids & set(subs) for umo, subs in self.data["subs"].items() if uids & set(subs)}

    # ------------------------------------------------------------ push bookkeeping
    def was_pushed(self, umo: str, match_id: str) -> bool:
        return match_id in self.data["pushed"].get(umo, [])

    def mark_pushed(self, umo: str, match_id: str) -> None:
        pushed = [m for m in self.data["pushed"].get(umo, []) if m != match_id]
        self.data["pushed"][umo] = [match_id, *pushed][:PUSHED_LIMIT]

    def queue(self, umo: str, match_id: str, uids: set[str]) -> None:
        pending = [p for p in self.data["pending"].get(umo, []) if p["match_id"] != match_id]
        pending.append({"match_id": match_id, "uids": sorted(uids), "at": time.time()})
        self.data["pending"][umo] = pending[-PENDING_LIMIT:]

    def take_pending(self, umo: str, count: int) -> list[dict]:
        """Oldest queued pushes that are still recent enough, removed from the queue."""
        fresh = [p for p in self.data["pending"].pop(umo, []) if time.time() - p["at"] < PENDING_MAX_AGE]
        taken, rest = fresh[:count], fresh[count:]
        if rest:
            self.data["pending"][umo] = rest
        return taken

    def has_pending(self, umo: str) -> bool:
        return bool(self.data["pending"].get(umo))

    # ------------------------------------------------------------ daily report data
    def add_records(self, match_id: str, records: list[dict]) -> None:
        """Keep one record per bound player in the match, and forget matches older than RECORD_MAX_AGE_MS."""
        by_uid = self.data["records"].setdefault(match_id, {})
        by_uid.update({r["uid"]: r for r in records})
        oldest = time.time() * 1000 - RECORD_MAX_AGE_MS
        for mid in [mid for mid, recs in self.data["records"].items()
                    if all(r["start_at"] < oldest for r in recs.values())]:
            del self.data["records"][mid]

    def records_for(self, uids: set[str], start_ms: int, end_ms: int) -> list[dict]:
        """Records of everyone in the matches that started inside [start_ms, end_ms) and had one of these players."""
        return [r for recs in self.data["records"].values() if uids & set(recs)
                for r in recs.values() if start_ms <= r["start_at"] < end_ms]
