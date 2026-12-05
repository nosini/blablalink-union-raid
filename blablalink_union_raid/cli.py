# SPDX-License-Identifier: AGPL-3.0-or-later

"""Command line interface."""

import argparse
import http.client
import json
import os
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from . import compare as comparison
from . import openbao, report
from .api import ApiError, Client, is_running, newest_season, season_list
from .history import HistoryError, Store
from .model import DataError, parse

FORMATS = {
    "table": report.table,
    "runs-csv": report.runs_csv,
    "summary-csv": report.summary_csv,
    "json": report.as_json,
}
DATA_KEYS = ("GetUnionRaidData", "GetUnionRaidDataOfGuildSeason")


def result_data(result):
    for key in DATA_KEYS:
        if key in result:
            return result[key]
    return result


def load(path):
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as exc:
        raise DataError(f"can't read {path}: {exc}") from None
    # A file written by `fetch` holds one response per endpoint.
    for key in DATA_KEYS:
        if isinstance(data, dict) and key in data:
            return data[key]
    return data


def choose_season(season_id=None, now=None):
    """(season id or None, whether it is running) for --season-id, or for
    the newest season without one.

    A running season has to be read like the website does, with the
    current-season request; the past-season request has no runs for it yet.
    Without the season list, a given id is read as a past season and no id
    as the current season.
    """
    now = time.time() if now is None else now
    try:
        seasons = season_list()
    except ApiError as exc:
        print(f"warning: {exc}", file=sys.stderr)
        return season_id, season_id is None
    if season_id is None:
        season = newest_season(seasons, now)
        if season is None:
            return None, True
    else:
        season = next((s for s in seasons
                       if str(s["id"]) == str(season_id)), None)
        if season is None:
            return str(season_id), False
    return str(season["id"]), is_running(season, now)


def fetch_season(args, client, season_id=None):
    """(season id or None, the raw responses) of the chosen season."""
    season_id, running = choose_season(season_id)
    if running:
        result = client.current_season(args.guild_id, args.area_id, args.openid)
    else:
        result = client.past_season(args.guild_id, args.area_id, season_id)
    return season_id, result


def write_private(path, text):
    """Write text to a file only its owner can read."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            os.fchmod(fd, 0o600)
        stream = os.fdopen(fd, "w", encoding="utf-8")
        fd = None
        with stream:
            stream.write(text)
    finally:
        if fd is not None:
            os.close(fd)


def cmd_fetch(args):
    client = Client(args.cookies, browser=args.cookies_from_browser)
    _, result = fetch_season(args, client, args.season_id)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.output:
        write_private(args.output, text + "\n")
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(text)


def clean_token(value):
    """The token from RAID_WRITE_TOKEN, without paste framing.

    A hidden prompt (`read -s`) can receive the terminal's bracketed-paste
    markers around a pasted value, which are not valid in a header.
    """
    token = (value or "").replace("\x1b[200~", "").replace("\x1b[201~", "")
    token = token.strip()
    if not token:
        raise SystemExit("error: set RAID_WRITE_TOKEN")
    if not token.isascii() or not token.isprintable() or " " in token:
        raise SystemExit("error: RAID_WRITE_TOKEN has spaces or control "
                         "characters in it; set it again")
    return token


def season_name(season_id):
    """S46 for the season id 1000046: the id is 1000000 plus the number."""
    text = str(season_id or "")
    if text.isascii() and text.isdigit() and int(text) > 1_000_000:
        return f"S{int(text) - 1_000_000}"
    return None


def season_id_of(name):
    """1000046 for the name S46; None for other names."""
    if (isinstance(name, str) and name[:1] in "sS"
            and name[1:].isascii() and name[1:].isdigit()
            and int(name[1:])):
        return str(1_000_000 + int(name[1:]))
    return None


def stored_name(name):
    """S46 for s46, so a lower-case season name is stored once."""
    return "S" + name[1:] if season_id_of(name) is not None else name


def write_token():
    """RAID_WRITE_TOKEN, or the OpenBao secret when BLABLALINK_UNION_RAID=
    openbao is set."""
    try:
        if openbao.selected():
            return clean_token(openbao.write_token())
    except openbao.OpenBaoError as exc:
        raise SystemExit(f"error: {exc}")
    return clean_token(os.environ.get("RAID_WRITE_TOKEN"))


def check_url(url):
    """The server address from --url, or SystemExit for an unsafe one."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url) \
            or "?" in url or "#" in url:
        raise SystemExit("error: --url must be an https address, or http on "
                         "localhost")
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise SystemExit("error: --url is not a valid address") from None
    local = parts.hostname in ("127.0.0.1", "::1", "localhost")
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or (parts.scheme == "http" and not local)
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment):
        raise SystemExit("error: --url must be an https address, or http on "
                         "localhost")
    try:
        parts.port
    except ValueError:
        raise SystemExit("error: --url has an invalid port")
    return url


def send(url, method, name, token, data=None, force=False, member=None):
    """Call the server's /seasons/<name> (or, with `member`, that member's
    remark under it) with the write token."""
    url = check_url(url)
    if not name or name in (".", ".."):
        raise SystemExit("error: invalid season name")
    path = f"/seasons/{urllib.parse.quote(name, safe='')}"
    if member is not None:
        if not member.strip() or member.strip() in (".", ".."):
            raise SystemExit("error: invalid member")
        path += f"/remarks/{urllib.parse.quote(member.strip(), safe='')}"
    request = urllib.request.Request(
        f"{url.rstrip('/')}{path}" + ("?force=1" if force else ""),
        method=method, data=data,
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    opener = urllib.request.build_opener(
        openbao.NoRedirect(), urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=60) as response:
            print(response.read().decode(errors="replace").strip())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"error: server said {exc.code}: "
                         f"{exc.read().decode(errors='replace').strip()}")
    except (urllib.error.URLError, http.client.HTTPException) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        raise SystemExit(f"error: can't reach {url}: {reason}")


def cmd_push(args):
    check_url(args.url)  # fail on a typo before a login or a fetch
    implied = season_id_of(args.season)
    if args.season_id and implied and str(args.season_id) != implied:
        raise SystemExit(f"error: --season {args.season} is season {implied}, "
                         f"not --season-id {args.season_id}")
    token = write_token()  # before any fetching: a login may open a browser
    client = Client(args.cookies, browser=args.cookies_from_browser)
    season_id, result = fetch_season(
        args, client, args.season_id or season_id_of(args.season))
    name = stored_name(args.season) if args.season \
        else season_name(season_id or "")
    if not name:
        raise SystemExit("error: couldn't tell which season this is; give "
                         "--season, e.g. S47")
    if not any(m.runs for m in parse(result_data(result))):
        # Expected between seasons; a timer should not fail for it.
        print(f"no runs yet for {name}; nothing pushed")
        return
    send(args.url, "PUT", name, token, json.dumps(result).encode(),
         args.force)


def cmd_remove(args):
    send(args.url, "DELETE", args.season, write_token())


def cmd_remark(args):
    if args.clear == (args.text is not None):
        raise SystemExit("error: give either the remark or --clear")
    if args.clear and args.no_runs:
        raise SystemExit("error: --no-runs goes with a remark, not --clear")
    check_url(args.url)
    season = stored_name(args.season)
    if args.clear:
        send(args.url, "DELETE", season, write_token(), member=args.member)
    else:
        send(args.url, "PUT", season, write_token(),
             json.dumps({"text": args.text, "no_runs": args.no_runs}
                        ).encode(), member=args.member)


def stored_seasons(args):
    """(members, name, previous members or None, previous name)."""
    store = Store(args.db)
    try:
        names = store.names()
        name = args.season or (names[-1] if names else None)
        if name is None:
            raise HistoryError("no seasons stored yet; use `ingest`")
        members = store.load(name)
        previous, previous_name = _previous(store, names, name, args)
        return members, previous, previous_name
    finally:
        store.close()


def _previous(store, names, name, args):
    if args.no_compare:
        return None, ""
    if args.against:
        return store.load(args.against), args.against
    if name in names and names.index(name) > 0:
        before = names[names.index(name) - 1]
        return store.load(before), before
    return None, ""


def cmd_report(args):
    if args.day is not None and args.day < 1:
        raise SystemExit("error: --day must be 1 or more")
    if args.input and args.season:
        raise SystemExit("error: give a file or --season, not both")
    if args.input:
        members = parse(load(args.input), args.lang)
        previous, previous_name = None, ""
        if args.against and not args.no_compare:
            store = Store(args.db)
            try:
                previous, previous_name = store.load(args.against), args.against
            finally:
                store.close()
    else:
        members, previous, previous_name = stored_seasons(args)
    only = None
    if args.member:
        wanted = args.member.casefold()
        only = {m.openid for m in members
                if wanted in m.nickname.casefold()
                or wanted == m.openid.casefold()}
    print(FORMATS[args.format](members, args.day, previous, previous_name,
                               only).rstrip("\n"))


def cmd_ingest(args):
    members = parse(load(args.input), args.lang)
    store = Store(args.db)
    try:
        replaced = store.save(args.season, members)
    finally:
        store.close()
    runs = sum(len(m.runs) for m in members)
    print(f"{'replaced' if replaced else 'stored'} season {args.season!r}: "
          f"{len(members)} members, {runs} runs ({store.path})")


def cmd_seasons(args):
    store = Store(args.db)
    try:
        seasons = store.seasons()
    finally:
        store.close()
    if not seasons:
        print("no seasons stored yet; use `ingest`")
    for name, when, members, total in seasons:
        print(f"{name}  ingested {when}  {members} members  {total:,} damage")


def cmd_compare(args):
    store = Store(args.db)
    try:
        names = store.names()
        if args.old and args.new:
            old_name, new_name = args.old, args.new
        elif len(names) >= 2 and not (args.old or args.new):
            old_name, new_name = names[-2:]
        elif args.old or args.new:
            raise HistoryError("give both --from and --to, or neither")
        else:
            raise HistoryError("need at least two stored seasons to compare "
                               f"(have {len(names)}); use `ingest`")
        changes = comparison.compare(store.load(old_name), store.load(new_name))
    finally:
        store.close()
    if args.format == "csv":
        print(comparison.as_csv(changes).rstrip("\n"))
    elif args.format == "json":
        print(comparison.as_json(changes, old_name, new_name))
    else:
        print(comparison.table(changes, old_name, new_name))


def login(parser):
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--cookies",
                       help="Netscape cookies.txt exported from the browser")
    group.add_argument("--cookies-from-browser", metavar="BROWSER",
                       help="read the login from a browser's cookie store, "
                       "NAME[+KEYRING][:PROFILE], e.g. brave (needs "
                       "gallery-dl)")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="blablalink-union-raid",
        description="Per-member Union Raid damage from blablalink.com.")
    sub = parser.add_subparsers(dest="command", required=True)

    fetch = sub.add_parser(
        "fetch", help="download the raw API responses (needs login cookies)")
    login(fetch)
    fetch.add_argument("--guild-id", help="default: your own union")
    fetch.add_argument("--area-id", type=int, help="default: your own union")
    fetch.add_argument("--openid", help="your openid, if the API asks for it")
    fetch.add_argument("--season-id", help="e.g. 1000047 for S47; default: "
                       "the newest season")
    fetch.add_argument("-o", "--output", help="write JSON here, not to stdout")
    fetch.set_defaults(func=cmd_fetch)

    push = sub.add_parser(
        "push", help="fetch a season and send it to the server "
        "(token in RAID_WRITE_TOKEN; run it from cron or a timer)")
    push.add_argument("--url", required=True, help="e.g. https://raid.example")
    push.add_argument("--season", help="name to store it under, e.g. S47; "
                      "a name like S47 also picks that season; default: "
                      "the season's own name")
    login(push)
    push.add_argument("--guild-id", help="default: your own union")
    push.add_argument("--area-id", type=int, help="default: your own union")
    push.add_argument("--openid", help="your openid, if the API asks for it")
    push.add_argument("--season-id", help="e.g. 1000047 for S47; default: "
                      "the one --season names, or the newest season")
    push.add_argument("--force", action="store_true",
                      help="replace a stored season even when this has far "
                      "fewer runs than it")
    push.set_defaults(func=cmd_push)

    remove = sub.add_parser(
        "remove", help="delete a season from the server "
        "(token in RAID_WRITE_TOKEN)")
    remove.add_argument("--url", required=True)
    remove.add_argument("--season", required=True, help="the stored name")
    remove.set_defaults(func=cmd_remove)

    remark = sub.add_parser(
        "remark", help="give a member a remark of your own for a season, "
        "shown on the server's day 2 sheet in place of the worked-out one "
        "(token in RAID_WRITE_TOKEN)")
    remark.add_argument("--url", required=True)
    remark.add_argument("--season", required=True, help="the stored name")
    remark.add_argument("member", help="nickname (or a unique part of it) "
                        "or openid")
    remark.add_argument("text", nargs="?", help="the remark, at most 64 "
                        "characters; quote it if it has spaces")
    remark.add_argument("--clear", action="store_true",
                        help="remove it, back to the worked-out remark")
    remark.add_argument("--no-runs", action="store_true",
                        help="the member has no runs in the season: give "
                        "their nickname in full, and they get a row of "
                        "their own on day 2")
    remark.set_defaults(func=cmd_remark)

    db = argparse.ArgumentParser(add_help=False)
    db.add_argument("--db", help="history database (default: "
                    "~/.local/share/blablalink-union-raid/history.sqlite3)")

    rep = sub.add_parser(
        "report", parents=[db], help="print damage per member and run")
    rep.add_argument("input", nargs="?", help="JSON written by `fetch`, or a "
                     "response saved from the browser's network tab; omit to "
                     "use a stored season")
    rep.add_argument("--season", help="a stored season (default: the latest)")
    rep.add_argument("--against", metavar="SEASON",
                     help="compare with this stored season (default for a "
                     "stored season: the one before it; none for a file)")
    rep.add_argument("--no-compare", action="store_true",
                     help="don't compare with another season")
    rep.add_argument("--format", choices=FORMATS, default="table")
    rep.add_argument("--day", type=int, help="only this day (1-based)")
    rep.add_argument("--member", help="only members matching this name/openid")
    rep.add_argument("--lang", default="en",
                     help="boss name language, for files; stored seasons keep "
                     "the language they were ingested with")
    rep.set_defaults(func=cmd_report)

    ingest = sub.add_parser(
        "ingest", parents=[db],
        help="add a season to the history (same name again replaces it)")
    ingest.add_argument("input", help="same files as `report`")
    ingest.add_argument("--season", required=True,
                        help="a name for this season, e.g. 2026-10 or its id")
    ingest.add_argument("--lang", default="en", help="boss name language")
    ingest.set_defaults(func=cmd_ingest)

    seasons = sub.add_parser("seasons", parents=[db],
                             help="list the stored seasons")
    seasons.set_defaults(func=cmd_seasons)

    comp = sub.add_parser(
        "compare", parents=[db],
        help="rank changes between two seasons (default: the last two by name)")
    comp.add_argument("--from", dest="old", help="the older season")
    comp.add_argument("--to", dest="new", help="the newer season")
    comp.add_argument("--format", choices=["table", "csv", "json"],
                      default="table")
    comp.set_defaults(func=cmd_compare)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except (ApiError, DataError, HistoryError, OSError) as exc:
        raise SystemExit(f"error: {exc}")
