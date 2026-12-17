"""HTTP access to gaggle.fun: public match files, Firebase login and the logged-in player's match list.

Endpoints and the public Firebase web key come from the official web app (gaggle.fun dashboard).
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import aiohttp

FIREBASE_WEB_KEY = "AIzaSyC-CT-cyhvSzpP95UeYA9yNs-pqXMek_jg"
PASSWORD_LOGIN_URL = f"https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={FIREBASE_WEB_KEY}"
REFRESH_URL = f"https://securetoken.googleapis.com/v1/token?key={FIREBASE_WEB_KEY}"
MATCH_LIST_URL = "https://us-central1-gaggle-staging.cloudfunctions.net/ggdPlayerMatch?action=FetchList"
MATCH_FILE_URL = "https://ggdmatchdata.gaggle.fun/match-timelines/{}.json"
ROLE_ICON_URL = "https://gaggle.fun/assets/images/ggd/role-icons/{}"

# The match file host answers 403 to requests that do not look like the web app.
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0 Safari/537.36",
    "Origin": "https://gaggle.fun",
    "Referer": "https://gaggle.fun/",
}

MATCH_LINK_RE = re.compile(r"gaggle\.fun/(?:dashboard/game-stats/match|game-log)/([A-Za-z0-9_-]{6,64})")
MATCH_ID_RE = re.compile(r"(?<![A-Za-z0-9])([UV]\d{18,24})(?![A-Za-z0-9])")


def timestamp_ms(value) -> int:
    """Dashboard timestamps can be ISO 8601 with nanoseconds or Unix seconds/ms."""
    try:
        if isinstance(value, str) and "T" in value:
            iso = re.sub(r"(\.\d{3})\d+", r"\1", value.strip()).replace("Z", "+00:00")
            stamp = datetime.fromisoformat(iso)
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return int(stamp.timestamp() * 1000)
        number = float(value)
        return int(number * 1000 if number < 1e11 else number)
    except (TypeError, ValueError, OverflowError, OSError):
        return 0

LOGIN_ERRORS = {
    "INVALID_LOGIN_CREDENTIALS": "邮箱或密码错误",
    "INVALID_PASSWORD": "邮箱或密码错误",
    "EMAIL_NOT_FOUND": "邮箱或密码错误",
    "INVALID_EMAIL": "邮箱格式不正确",
    "USER_DISABLED": "该账号已被停用",
    "TOO_MANY_ATTEMPTS_TRY_LATER": "尝试次数过多，请稍后再试",
}
EXPIRED_TOKEN_ERRORS = ("INVALID_REFRESH_TOKEN", "TOKEN_EXPIRED", "USER_DISABLED", "USER_NOT_FOUND", "INVALID_GRANT_TYPE")


def find_match_ids(text: str) -> list[str]:
    """Match IDs from gaggle.fun match links or bare IDs such as U056161220261327542586."""
    found = [m.group(1) for m in MATCH_LINK_RE.finditer(text)] + [m.group(1) for m in MATCH_ID_RE.finditer(text)]
    return list(dict.fromkeys(found))


class GaggleError(Exception):
    pass


class LoginExpired(GaggleError):
    """The stored refresh token no longer works; the player has to log in again."""


def _firebase_error(data) -> str:
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        return str(data["error"].get("message") or "")
    return ""


class GaggleClient:
    def __init__(self, proxy: str = ""):
        self.proxy = proxy or None
        self._session: aiohttp.ClientSession | None = None
        self._id_tokens: dict[str, tuple[str, float]] = {}  # refresh token -> (id token, expiry time)

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _http(self) -> aiohttp.ClientSession:
        # trust_env picks up AstrBot's global http_proxy setting (exported as HTTPS_PROXY).
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=30))
        return self._session

    async def _json(self, method: str, url: str, **kwargs) -> tuple[int, object]:
        try:
            async with self._http().request(method, url, proxy=self.proxy, **kwargs) as resp:
                text = await resp.text()
                try:
                    data = await resp.json(content_type=None)
                except ValueError:
                    data = text
                return resp.status, data
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise GaggleError(f"连接 gaggle.fun 失败：{type(exc).__name__}") from exc

    # ------------------------------------------------------------ public data
    async def fetch_match(self, match_id: str, file_name: str = "") -> dict | None:
        """The full match timeline. Older matches are stored under the list entry's fileName instead of the ID."""
        for name in dict.fromkeys(n for n in (match_id, file_name) if n):
            status, data = await self._json("GET", MATCH_FILE_URL.format(name), headers=BROWSER_HEADERS)
            if status == 200 and isinstance(data, dict) and data.get("playerData"):
                return data
            if status not in (403, 404):
                raise GaggleError(f"读取对局失败：HTTP {status}")
        return None

    async def fetch_role_icon(self, file_names: list[str]) -> bytes | None:
        for name in file_names:
            try:
                async with self._http().get(ROLE_ICON_URL.format(name), proxy=self.proxy, headers=BROWSER_HEADERS) as resp:
                    # unknown paths return the web app's index.html with status 200
                    if resp.status == 200 and resp.content_type.startswith("image/"):
                        return await resp.read()
            except (aiohttp.ClientError, TimeoutError):
                return None
        return None

    # ------------------------------------------------------------ login
    async def password_login(self, email: str, password: str) -> dict:
        body = {"email": email, "password": password, "returnSecureToken": True, "clientType": "CLIENT_TYPE_WEB"}
        status, data = await self._json("POST", PASSWORD_LOGIN_URL, json=body)
        if status != 200 or not isinstance(data, dict):
            code = _firebase_error(data)
            raise GaggleError(LOGIN_ERRORS.get(code.split(" ")[0], f"登录失败：{code or f'HTTP {status}'}"))
        self._id_tokens[data["refreshToken"]] = (data["idToken"], time.time() + int(data.get("expiresIn", 3600)) - 120)
        return {"uid": data["localId"], "refresh_token": data["refreshToken"]}

    async def refresh_login(self, refresh_token: str) -> dict:
        """Exchange a refresh token for an ID token. Returns uid, id_token and the (possibly rotated) refresh token."""
        form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
        status, data = await self._json("POST", REFRESH_URL, data=form)
        if status != 200 or not isinstance(data, dict):
            code = _firebase_error(data)
            if code.split(" ")[0] in EXPIRED_TOKEN_ERRORS:
                raise LoginExpired(code)
            raise GaggleError(f"刷新登录失败：{code or f'HTTP {status}'}")
        new_refresh = data.get("refresh_token") or refresh_token
        self._id_tokens[new_refresh] = (data["id_token"], time.time() + int(data.get("expires_in", 3600)) - 120)
        return {"uid": data["user_id"], "id_token": data["id_token"], "refresh_token": new_refresh}

    async def id_token(self, refresh_token: str) -> tuple[str, str]:
        """A valid ID token for the account, plus the refresh token to keep storing."""
        cached = self._id_tokens.get(refresh_token)
        if cached and cached[1] > time.time():
            return cached[0], refresh_token
        fresh = await self.refresh_login(refresh_token)
        return fresh["id_token"], fresh["refresh_token"]

    # ------------------------------------------------------------ player data
    async def fetch_match_list(self, uid: str, refresh_token: str) -> tuple[dict, str]:
        """The dashboard's "Match Stats" data (latestMatches, winRate, ...) and the refresh token to keep."""
        id_token, refresh_token = await self.id_token(refresh_token)
        headers = {"Authorization": f"Bearer {id_token}"}
        status, data = await self._json("POST", MATCH_LIST_URL, json={"uid": uid}, headers=headers)
        if status in (401, 403):
            self._id_tokens.pop(refresh_token, None)
            raise GaggleError(f"对局列表拒绝访问：HTTP {status}")
        if status != 200 or not isinstance(data, dict):
            raise GaggleError(f"读取对局列表失败：HTTP {status}")
        body = data.get("body") if isinstance(data.get("body"), dict) else data
        for match in body.get("latestMatches") or []:
            for field in ("startAt", "endAt"):
                match[field] = timestamp_ms(match.get(field))
        return body, refresh_token
