# SPDX-License-Identifier: AGPL-3.0-or-later

"""Fetch Union Raid data from the blablalink.com API.

The data is protected: the request has to carry the login cookies of an
account in the union. Export them from a logged-in browser as a Netscape
cookies.txt file; they are only sent to api.blablalink.com.
"""

from http.cookiejar import CookieJar, LoadError, MozillaCookieJar
import http.client
import json
import sqlite3
import sys
import urllib.error
import urllib.request

API = "https://api.blablalink.com/api/game/proxy/Game"
NOT_LOGGED_IN = 300001
# The website's list of Union Raid seasons, its /raid/raid_list.json. The
# site's getIngameResourceUrl hashes that path into this one. It is public.
SEASON_LIST = ("https://sg-tools-cdn.blablalink.com/"
               "rm-58/a7f993363fe3e2df8a4a7e579decc872.json")
DAY = 24 * 60 * 60


class ApiError(RuntimeError):
    pass


def short_openid(openid):
    """The website sends only the last part of '29080-123…' for the current season."""
    return openid.split("-")[-1]


DOMAIN = ".blablalink.com"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _allowed(domain):
    domain = (domain or "").lstrip(".").lower()
    return domain == "blablalink.com" or domain.endswith(".blablalink.com")


def _filtered(jar):
    """A jar with only cookies for blablalink.com and its subdomains."""
    clean = CookieJar()
    for cookie in jar:
        if _allowed(cookie.domain):
            clean.set_cookie(cookie)
    return clean


def season_list(timeout=30):
    """The seasons, each with its `id`, `start_ts` and `caculate_ts`."""
    try:
        with urllib.request.urlopen(SEASON_LIST, timeout=timeout) as response:
            seasons = json.load(response)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ApiError(f"can't read the season list: {exc}") from None
    if not isinstance(seasons, list):
        raise ApiError("can't read the season list: it isn't a list")
    return [s for s in seasons if isinstance(s, dict) and s.get("id")]


def _ts(season, key):
    value = season.get(key)
    if isinstance(value, bool):
        return 0
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return value if value > 0 else 0


def newest_season(seasons, now):
    """The season that started last, or None."""
    started = [s for s in seasons if 0 < _ts(s, "start_ts") <= now]
    return max(started, key=lambda s: _ts(s, "start_ts"), default=None)


def is_running(season, now):
    """Whether the website still shows this season as the current one.

    It does from the start until a day after the results are calculated,
    and reads it with GetUnionRaidData then; GetUnionRaidDataOfGuildSeason
    has no runs for it until that time.
    """
    start = _ts(season, "start_ts")
    calc = (_ts(season, "caculate_ts") or _ts(season, "calculate_ts")
            or _ts(season, "end_ts"))
    return 0 < start <= calc and start <= now <= calc + DAY


def browser_cookies(spec):
    """Cookies of blablalink.com from a browser's own cookie store.

    `spec` is NAME[+KEYRING][:PROFILE], e.g. "brave" or "brave:Profile 1".
    Uses gallery-dl's extractor (pip install gallery-dl), which also reads
    the browser's key from the desktop keyring for encrypted cookies.
    """
    try:
        from gallery_dl.cookies import load_cookies
    except ImportError:
        raise ApiError("--cookies-from-browser needs gallery-dl: "
                       "pip install gallery-dl") from None
    name, _, profile = spec.partition(":")
    name, _, keyring = name.partition("+")
    try:
        cookies = load_cookies((name, profile or None, keyring or None,
                                None, DOMAIN))
    except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
        raise ApiError(f"can't read cookies from {spec!r}: {exc}") from None
    # gallery-dl returns a list of cookies; cookies it couldn't decrypt are
    # left out of it.
    jar = CookieJar()
    for cookie in cookies:
        jar.set_cookie(cookie)
    jar = _filtered(jar)
    if not len(jar):
        raise ApiError(f"{spec!r} gave no blablalink.com cookies: log in "
                       "there first, check the profile name, and see the "
                       "messages above (the browser's cookies may be "
                       "encrypted with a key from the desktop keyring)")
    return jar


def area_number(area_id):
    try:
        return int(area_id)
    except (TypeError, ValueError):
        raise ApiError(f"couldn't read your union's area {area_id!r}; "
                       "give --area-id") from None


class Client:
    def __init__(self, cookies_path=None, timeout=30, browser=None):
        if bool(cookies_path) == bool(browser):
            raise ApiError("give either a cookies file or a browser")
        if browser:
            self.jar = browser_cookies(browser)
        else:
            jar = MozillaCookieJar(cookies_path)
            try:
                jar.load(ignore_discard=True, ignore_expires=True)
            except (LoadError, UnicodeDecodeError):
                raise ApiError(f"cannot read cookies file {cookies_path!r}: "
                               "invalid Netscape format") from None
            self.jar = _filtered(jar)
        self.opener = urllib.request.build_opener(
            NoRedirect(), urllib.request.HTTPCookieProcessor(self.jar))
        self.timeout = timeout

    def call(self, endpoint, params):
        request = urllib.request.Request(
            f"{API}/{endpoint}", method="POST",
            data=json.dumps(params).encode(),
            headers={"Content-Type": "application/json",
                     "Origin": "https://www.blablalink.com",
                     "Referer": "https://www.blablalink.com/"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = json.load(response)
        except urllib.error.HTTPError as exc:
            raise ApiError(f"the API answered HTTP {exc.code}") from None
        except (OSError, http.client.HTTPException, ValueError) as exc:
            reason = getattr(exc, "reason", None) or type(exc).__name__
            raise ApiError(f"can't read the API's answer: {reason}") from None
        if not isinstance(body, dict):
            raise ApiError("can't read the API's answer: not a JSON object")
        if body.get("code") == NOT_LOGGED_IN:
            raise ApiError("not logged in: the cookies are missing, expired "
                           "or not those of blablalink.com")
        if body.get("code"):
            raise ApiError(f"API error {body['code']}: {body.get('msg')}")
        return body

    def my_union(self):
        """(guild_id, area_id, openid or None) of the logged-in account.

        The website does the same: it reads the `card` of GetMyGuildInfo.
        The openid is only taken from there if the card carries one.
        """
        body = self.call("GetMyGuildInfo", {})
        data = body.get("data")
        card = data.get("card") if isinstance(data, dict) else None
        if not isinstance(card, dict) or not card.get("guild_id"):
            raise ApiError(
                f"couldn't find your union (API code {body.get('code')}: "
                f"{body.get('msg')}). Is this account in a union, and does it "
                f"have a game account linked on blablalink.com? Otherwise "
                f"give --guild-id and --area-id")
        openid = next((str(v) for k, v in card.items()
                       if v and k.lower().replace("_", "") in
                       ("openid", "intlopenid")), None)
        return str(card["guild_id"]), card.get("nikke_area_id"), openid

    def current_season(self, guild_id=None, area_id=None, openid=None):
        if not guild_id or not area_id:
            found_guild, found_area, found_openid = self.my_union()
            guild_id = guild_id or found_guild
            area_id = area_id or found_area
            openid = openid or found_openid
        if area_id is None:
            raise ApiError("couldn't find your union's area; give --area-id")
        params = {"guild_id": guild_id, "nikke_area_id": area_number(area_id)}
        if openid:
            params["intl_open_id"] = short_openid(openid)
        result = {
            "GetUnionRaidData": self.call("GetUnionRaidData", params),
            "GetUnionRaidLevelInfo": self.call("GetUnionRaidLevelInfo", params),
        }
        # The union's members as they are now, so the sheets can list who
        # has no runs; only for the running season, since a past season's
        # members may have been others. The union page asks the same.
        try:
            result["GetGuildMembers"] = self.call("GetGuildMembers", {
                "guild_id": guild_id,
                "nikke_area_id": str(area_number(area_id))})
        except ApiError as exc:
            print(f"warning: can't read the union's member list: {exc}",
                  file=sys.stderr)
        return result

    def past_season(self, guild_id, area_id, season_id):
        if not guild_id or not area_id:
            found_guild, found_area, _ = self.my_union()
            guild_id = guild_id or found_guild
            area_id = area_id or found_area
        if area_id is None:
            raise ApiError("couldn't find your union's area; give --area-id")
        params = {"area_id": area_number(area_id), "guild_id": guild_id,
                  "season_id": str(season_id)}
        return {
            "GetUnionRaidDataOfGuildSeason":
                self.call("GetUnionRaidDataOfGuildSeason", params),
            "GetUnionRaidLevelDataOfGuildSeason":
                self.call("GetUnionRaidLevelDataOfGuildSeason", params),
        }
