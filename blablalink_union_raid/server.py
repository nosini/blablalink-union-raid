# SPDX-License-Identifier: AGPL-3.0-or-later

"""HTTP service that receives seasons from `push` and serves reports.

Two bearer tokens: the write token (PUT /seasons/<name>, used by `push`) and
the read token (GET endpoints, used by the Discord bot). TLS and public
exposure are the reverse proxy's job; this listens on plain HTTP.

    PUT /seasons/<name>      body: JSON written by `fetch`; refused when it
                             has no runs, or less than half of the stored
                             runs, unless ?force=1
    DELETE /seasons/<name>   remove a season (write token)
    PUT /seasons/<name>/remarks/<member>
                             body: {"text": "..."}; the union leader's own
                             remark for a member (name or openid), shown in
                             place of the worked-out one on day 2; with
                             "no_runs": true, <member> may also be the
                             nickname of a member without runs

A season's JSON from `fetch` may carry GetGuildMembers, the union's members
when it was fetched; they are stored with it, and the sheets list those
who have no runs on a day.
    DELETE /seasons/<name>/remarks/<member>
                             back to the worked-out remark (write token)
    GET /seasons             one line per stored season
    GET /report?season=&day=&member=
    GET /compare?from=&to=
    GET /history             every season's runs per member, as JSON only
    GET /card[.png]          the sheet as an image for the bot to attach, or
                             as a link-preview page: they answer the read
                             token, or anyone with RAID_PUBLIC_CARD=1

The GET endpoints answer with a text table, or with JSON for ?format=json
(the Discord bot's input). `/card` answers with the HTML page whose Open
Graph tags describe the sheet, `/card.png` with the whole sheet as one image; anyone with the link can
read the raid data.
"""

from collections import OrderedDict
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socket
import sys
import threading
from urllib.parse import parse_qs, unquote, urlsplit

from . import card
from . import compare as comparison
from . import report
from . import sheet
from .history import HistoryError, Store
from .api import short_openid
from .model import DataError, Member, days, parse, roster
from .text import plain

MAX_BODY = 20 * 1024 * 1024
NAME = re.compile(r"[\w.\-]{1,64}")
REMARK_CHARS = 64
MAX_REMARK_BODY = 4096
REMARK_PATH = re.compile(r"/seasons/([^/]+)/remarks/([^/]+)")
NICKNAME_CHARS = 64
# The made-up openid of a member without runs who has a remark: an openid
# from the API is a number, so it can't start with this.
RUNLESS = "~"
DATA_KEYS = ("GetUnionRaidData", "GetUnionRaidDataOfGuildSeason")

PRIVATE = (("Cache-Control", "private, no-store"),)
# The longest card cache buster kept: the bot's is the push time (23
# characters), a dash and 8 of a remarks hash.
MAX_VERSION = 64
_PNG_CACHE = OrderedDict()
_PNG_CACHE_LOCK = threading.Lock()
_PNG_CACHE_SIZE = 16


def cached_png(table):
    """Rendered bytes keyed by the sheet's content, not its cache buster."""
    key = repr(table)
    with _PNG_CACHE_LOCK:
        if key in _PNG_CACHE:
            _PNG_CACHE.move_to_end(key)
            return _PNG_CACHE[key]
    image = card.png(table)
    with _PNG_CACHE_LOCK:
        _PNG_CACHE[key] = image
        _PNG_CACHE.move_to_end(key)
        while len(_PNG_CACHE) > _PNG_CACHE_SIZE:
            _PNG_CACHE.popitem(last=False)
    return image


def _no_constants(value):
    raise ValueError(f"invalid JSON number {value}")


def raid_data(data):
    for key in DATA_KEYS:
        if isinstance(data, dict) and key in data:
            return data[key]
    return data


def brief(members, remarks=None):
    """Each member's damage per day and run, without squads and the like,
    and the leader's own remark where there is one."""
    remarks = remarks or {}
    return [{"openid": m.openid, "member": m.nickname, "days": {
        str(d): {"total": m.day_total(d), "runs": [
            {"run": r.number, "damage": r.damage, "final_hit": r.final_hit}
            for r in m.day_runs(d)]}
        for d in days([m])},
        **({"remark": remarks[m.openid]} if m.openid in remarks else {})}
        for m in members]


class MemberError(LookupError):
    """No member, or more than one, matches; the message says which."""


def find_member(members, who, partial=True):
    """The member whose openid or nickname is `who` (ignoring case), or
    failing that (with `partial`) the only one whose nickname contains it."""
    wanted = who.strip().casefold()
    if not wanted:
        raise MemberError("no member given")
    tests = [lambda m: wanted in (m.openid.casefold(),
                                  m.nickname.strip().casefold())]
    if partial:
        tests.append(lambda m: wanted in m.nickname.casefold())
    for test in tests:
        found = [m for m in members if test(m)]
        if len(found) == 1:
            return found[0]
        if found:
            raise MemberError(
                f"{len(found)} members match {plain(who)!r}: " + ", ".join(
                    f"{plain(m.nickname)} ({m.openid})" for m in found)
                + "; give the openid")
    raise MemberError(f"no member matches {plain(who)!r}")


def remark_body(body):
    """(remark, no_runs) from a PUT body; the remark is one short line of
    printable text."""
    data = json.loads(body, parse_constant=_no_constants)
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str):
        raise ValueError('expected {"text": "..."}')
    no_runs = data.get("no_runs", False)
    if not isinstance(no_runs, bool):
        raise ValueError("no_runs is true or false")
    text = one_line(text)
    if not text:
        raise ValueError("the remark is empty")
    if len(text) > REMARK_CHARS:
        raise ValueError(f"the remark is longer than {REMARK_CHARS} "
                         "characters")
    return text, no_runs


def one_line(text):
    return " ".join(plain(text).split())


def runless_key(nickname):
    """The made-up openid under which a member without runs keeps a remark."""
    return RUNLESS + one_line(nickname).casefold()


class People:
    """Who a season shows: the members with runs, then those of the union's
    member list without runs and those the leader gave a remark without
    runs, as Members without runs."""

    def __init__(self, members):
        self.members = list(members)
        self.ids = {}
        self.names = {}
        for m in self.members:
            self.add(m)

    def add(self, member):
        self.alias(member.openid, member)
        self.names.setdefault(one_line(member.nickname).casefold(),
                              []).append(member)

    def alias(self, member_id, member):
        """Let `member_id` (an openid or a member list id) find `member`."""
        if member_id.startswith(RUNLESS):
            self.ids.setdefault(member_id, member)
        else:
            self.ids.setdefault(short_openid(member_id), member)

    def find(self, member_id=None, nickname=None):
        """The member with this id, or the only one with this nickname."""
        if member_id:
            key = member_id if member_id.startswith(RUNLESS) \
                else short_openid(member_id)
            if key in self.ids:
                return self.ids[key]
        if not nickname or not one_line(nickname):
            return None
        found = self.names.get(one_line(nickname).casefold(), [])
        return found[0] if len(found) == 1 else None

    def join(self, member):
        self.members.append(member)
        self.add(member)


def season_people(store, name, members, keys=None):
    """(everyone the season shows, openid -> the leader's own remark).

    A member of the union's list is matched to runs by id, or failing that
    by nickname, but never to a member another entry of the list already
    matched. A remark given to a member without runs goes to the member
    with that nickname once they are listed or have runs, as long as only
    one has it.

    `keys`, a dict, gets each member's openid -> every stored remark key
    that reaches them: a remark set before the member had runs is stored
    under their member list id, one set after under their openid.
    """
    people = People(members)
    claimed = set()
    unmatched = []
    for member_id, nickname in store.roster(name):
        member = people.find(member_id)
        if member is not None and id(member) not in claimed:
            claimed.add(id(member))
        else:
            unmatched.append((member_id, nickname))
    for member_id, nickname in unmatched:
        member = people.find(nickname=nickname)
        if member is not None and id(member) not in claimed:
            people.alias(member_id, member)
        else:
            member = Member(member_id, nickname)
            people.join(member)
        claimed.add(id(member))
    own = {}
    keys = {} if keys is None else keys

    def attach(key, member, text):
        keys.setdefault(member.openid, []).append(key)
        # the remark stored under the member's own openid wins
        if key == member.openid or member.openid not in own:
            own[member.openid] = text

    remarks = store.remarks(name)
    for key in sorted(remarks):
        if not key.startswith(RUNLESS):
            member = people.find(key)
            if member:
                attach(key, member, remarks[key])
    for key, nickname in store.runless(name):
        if key not in remarks:
            continue
        member = people.find(nickname=nickname)
        if member is None:
            member = Member(key, nickname)
            people.join(member)
        attach(key, member, remarks[key])
    return people.members, own


def runless_entry(member, own, day):
    """The report JSON of a member without runs."""
    return {"openid": member.openid, "member": member.nickname, "total": 0,
            "level": 0, "days": {}, **({"rank": None} if day is None else {}),
            **({"remark": own[member.openid]}
               if member.openid in own else {})}


def make_handler(store, lock, write_token, read_token):
    def allowed(header, token):
        return hmac.compare_digest(header.encode(), f"Bearer {token}".encode())

    class Handler(BaseHTTPRequestHandler):
        server_version = "union-raid"
        timeout = 10
        HEADER_DEADLINE = 15

        def setup(self):
            """Start the deadline for the request line and headers.

            A slow client could otherwise keep a slot forever by sending
            one byte per receive timeout. It starts here, before the request
            line is read, and stops once the headers are parsed, so the body
            of an authorised PUT is not affected.
            """
            super().setup()
            self._header_guard = threading.Lock()
            self._headers_done = False
            self._header_expired = False
            self._header_timer = threading.Timer(self.HEADER_DEADLINE,
                                                 self._expire)
            self._header_timer.daemon = True
            self._header_timer.start()

        def _expire(self):
            with self._header_guard:
                if self._headers_done:
                    return
                self._header_expired = True
                try:
                    self.connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

        def _stop_deadline(self):
            with self._header_guard:
                self._headers_done = True
            self._header_timer.cancel()

        def parse_request(self):
            try:
                parsed = super().parse_request()
            except OSError:
                parsed = False
            self._stop_deadline()
            if self._header_expired:
                self.close_connection = True
                return False
            return parsed

        def finish(self):
            self._stop_deadline()   # a request that never got its headers
            super().finish()

        def reply(self, status, text, kind="text/plain", headers=()):
            body = text.encode() if isinstance(text, str) else text
            self.send_response(status)
            if kind.startswith("image/"):
                self.send_header("Content-Type", kind)
            else:
                self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def authorized(self, token):
            if allowed(self.headers.get("Authorization", ""), token):
                return True
            self.reply(401, "unauthorized\n")
            return False

        def remark(self, match):
            """PUT or DELETE the leader's own remark for one member."""
            if not self.authorized(write_token):
                return
            name, who = unquote(match.group(1)), unquote(match.group(2))
            text, no_runs = None, False
            if self.command == "PUT":
                if self.headers.get("Transfer-Encoding"):
                    return self.reply(411, "length required\n")
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self.reply(400, "bad Content-Length\n")
                if not 0 < length <= MAX_REMARK_BODY:
                    return self.reply(413, "body missing or too large\n")
                try:
                    text, no_runs = remark_body(self.rfile.read(length))
                except (ValueError, RecursionError) as exc:
                    return self.reply(400, f"bad remark: {exc}\n")
                if no_runs and not 0 < len(one_line(who)) <= NICKNAME_CHARS:
                    return self.reply(400, "a member without runs needs a "
                                      f"nickname of 1 to {NICKNAME_CHARS} "
                                      "characters\n")
            try:
                with lock:
                    keys = {}
                    everyone, _ = season_people(store, name,
                                                store.load(name), keys)
                    try:
                        member = find_member(everyone, who,
                                             partial=not no_runs)
                    except MemberError as exc:
                        if not (no_runs and str(exc).startswith("no ")):
                            raise
                        member = Member(runless_key(who), one_line(who))
                    runless = member.openid.startswith(RUNLESS)
                    # every other key the member's remark may be under
                    others = [k for k in keys.get(member.openid, [])
                              if k != member.openid]
                    if runless:
                        changed = store.set_remark(
                            name, member.openid, text, member.nickname,
                            replaces=others)
                    else:
                        key = runless_key(member.nickname)
                        changed = store.set_remark(
                            name, member.openid, text,
                            replaces=others + [key] * (key not in others))
            except HistoryError as exc:
                return self.reply(404, f"{exc}\n")
            except MemberError as exc:
                if not str(exc).startswith("no "):
                    return self.reply(409, f"{exc}\n")
                hint = "; for a member without runs in the season, use " \
                    "remark --no-runs" if self.command == "PUT" else ""
                return self.reply(404, f"{exc}{hint}\n")
            nickname = plain(member.nickname)
            if text:
                who = "no runs" if runless else member.openid
                return self.reply(200, f"{name}: {nickname} ({who})"
                                  f" now has the remark {text!r}\n")
            if not changed:
                return self.reply(404, f"{name}: {nickname} has no remark "
                                  "of the leader's own\n")
            self.reply(200, f"{name}: {nickname} has the worked-out remark "
                       "again\n")

        def do_PUT(self):
            remark = REMARK_PATH.fullmatch(urlsplit(self.path).path)
            if remark:
                return self.remark(remark)
            match = re.fullmatch(r"/seasons/([^/]+)", urlsplit(self.path).path)
            if not match:
                return self.reply(404, "not found\n")
            if not self.authorized(write_token):
                return
            name = unquote(match.group(1))
            force = parse_qs(urlsplit(self.path).query).get("force") == ["1"]
            if not NAME.fullmatch(name):
                return self.reply(400, "bad season name\n")
            if self.headers.get("Transfer-Encoding"):
                return self.reply(411, "length required\n")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self.reply(400, "bad Content-Length\n")
            if not 0 < length <= MAX_BODY:
                return self.reply(413, "body missing or too large\n")
            try:
                body = json.loads(self.rfile.read(length),
                                  parse_constant=_no_constants)
                members = parse(raid_data(body))
                listed = roster(body.get("GetGuildMembers")) \
                    if isinstance(body, dict) else None
            except (ValueError, RecursionError, DataError) as exc:
                return self.reply(400, f"not union raid data: {exc}\n")
            runs = sum(len(m.runs) for m in members)
            if not runs:
                return self.reply(422, "no runs in this data; not stored\n")
            conflict = None
            with lock:
                have = store.run_count(name)
                if have and runs * 2 < have and not force:
                    conflict = (f"{name} has {have} runs stored and this has "
                                f"{runs}; not replaced "
                                f"(use force to override)\n")
                else:
                    replaced = store.save(name, members, listed)
            if conflict:
                return self.reply(409, conflict)
            self.reply(200, f"{'replaced' if replaced else 'stored'} {name}: "
                       f"{len(members)} members, {runs} runs\n")

        def do_DELETE(self):
            remark = REMARK_PATH.fullmatch(urlsplit(self.path).path)
            if remark:
                return self.remark(remark)
            match = re.fullmatch(r"/seasons/([^/]+)", urlsplit(self.path).path)
            if not match:
                return self.reply(404, "not found\n")
            if not self.authorized(write_token):
                return
            name = unquote(match.group(1))
            with lock:
                removed = store.delete(name)
            if not removed:
                return self.reply(404, f"no season named {name}\n")
            self.reply(200, f"removed {name}\n")

        def do_GET(self):
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path in ("/card", "/card.png"):
                return self.card(url.path, query)
            if url.path not in ("/seasons", "/report", "/compare", "/history"):
                return self.reply(404, "not found\n")
            if not self.authorized(read_token):
                return
            if url.path == "/compare" and bool(query.get("from")) \
                    != bool(query.get("to")):
                return self.reply(
                    400, "give both from and to, or neither\n")
            if url.path == "/report" and "day" in query:
                try:
                    day = int(query["day"])
                except ValueError:
                    pass
                else:
                    if day < 1:
                        return self.reply(400, "day must be at least 1\n")
            as_json = query.get("format") == "json" or url.path == "/history"
            try:
                with lock:
                    text = (self.read_json if as_json else self.read)(
                        url.path, query)
            except (HistoryError, ValueError) as exc:
                return self.reply(404, f"{exc}\n")
            self.reply(200, text + "\n",
                       "application/json" if as_json else "text/plain")

        def selected(self, query):
            """(name, members, previous name, previous members or None)."""
            names = store.names()
            if not names:
                raise HistoryError("no seasons stored yet")
            name = query.get("season") or names[-1]
            members = store.load(name)
            before = names.index(name) - 1
            if before < 0:
                return name, members, "", None
            return name, members, names[before], store.load(names[before])

        def pair(self, query):
            names = store.names()
            if query.get("from") and query.get("to"):
                old, new = query["from"], query["to"]
            elif len(names) >= 2:
                old, new = names[-2:]
            else:
                raise HistoryError("need at least two stored seasons")
            return old, new, comparison.compare(store.load(old),
                                                store.load(new))

        def read_json(self, path, query):
            if path == "/history":
                seasons = []
                for n, w, _, _ in store.seasons():
                    everyone, own = season_people(store, n, store.load(n))
                    seasons.append({"name": n, "ingested_at": w,
                                    "members": brief(everyone, own)})
                return json.dumps({"remarks": remarks_on(),
                                   "seasons": seasons})
            if path == "/seasons":
                return json.dumps([
                    {"name": n, "ingested_at": w, "members": m, "total": t}
                    for n, w, m, t in store.seasons()])
            if path == "/compare":
                old, new, changes = self.pair(query)
                # the card link's cache buster: the newer of the two pushes
                when = max(w for n, w, _, _ in store.seasons()
                           if n in (old, new))
                return comparison.as_json(changes, old, new, when)
            name, members, before, previous = self.selected(query)
            wanted = (query.get("member") or "").casefold()
            only = {m.openid for m in members
                    if wanted in m.nickname.casefold()} if wanted else None
            day = int(query["day"]) if "day" in query else None
            when = next(w for n, w, _, _ in store.seasons() if n == name)
            everyone, own = season_people(store, name, members)
            shown = json.loads(report.as_json(
                members, day, previous, before, only))
            for m in shown:
                if m["openid"] in own:
                    m["remark"] = own[m["openid"]]
            shown += [runless_entry(m, own, day)
                      for m in everyone[len(members):]
                      if not wanted or wanted in m.nickname.casefold()]
            return json.dumps({
                "season": name, "ingested_at": when,
                # the season's last day so far, whichever members are shown
                "last_day": max(days(members), default=0),
                "compared_with": before if previous else None,
                "remarks": remarks_on(),
                "members": shown,
                "previous_members": brief(previous or [])})

        def read(self, path, query):
            names = store.names()
            if path == "/seasons":
                return "\n".join(
                    f"{n}  {w}  {m} members  {t:,} damage"
                    for n, w, m, t in store.seasons()) or "no seasons"
            if path == "/report":
                if not names:
                    raise HistoryError("no seasons stored yet")
                name = query.get("season") or names[-1]
                members = store.load(name)
                before = names.index(name) - 1 if name in names else -1
                previous = store.load(names[before]) if before >= 0 else None
                only = None
                if query.get("member"):
                    wanted = query["member"].casefold()
                    only = {m.openid for m in members
                            if wanted in m.nickname.casefold()}
                day = int(query["day"]) if "day" in query else None
                return report.table(
                    members, day, previous,
                    names[before] if previous else "", only).rstrip("\n")
            if len(names) < 2 and not (query.get("from") and query.get("to")):
                raise HistoryError("need at least two stored seasons")
            old, new = (query.get("from"), query.get("to")) \
                if query.get("from") and query.get("to") else names[-2:]
            return comparison.table(
                comparison.compare(store.load(old), store.load(new)), old, new)

        def card(self, path, query):
            """The sheet as images (or as a link-preview page, same routes).

            The bot fetches the images with its read token. A link preview
            needs the routes public, because Discord's crawler cannot send
            a token: set RAID_PUBLIC_CARD=1 for that (anyone with the link
            can then read the raid data, member names included).

            `?from=&to=` compares two seasons, `?season=&boss=&day=` is
            each member's damage on one boss (see `sheet.boss`), anything
            else is the report (`?season=&day=`, the last day without
            `day`); `v` is ignored
            here, but kept in the links so a new push makes Discord's
            30-minute cache fetch fresh data.
            """
            public = os.environ.get("RAID_PUBLIC_CARD") == "1"
            if not public and not self.authorized(read_token):
                return
            if bool(query.get("from")) != bool(query.get("to")):
                return self.reply(
                    400, "give both from and to, or neither\n")
            if "day" in query:
                try:
                    day = int(query["day"])
                except ValueError:
                    pass
                else:
                    if day < 1:
                        return self.reply(400, "day must be at least 1\n")
            params = {k: query[k] for k in ("v", "season", "day", "from", "to",
                                            "boss")
                      if k in query}
            if len(params.get("v", "")) > MAX_VERSION:
                del params["v"]
            try:
                with lock:
                    if "from" in query and "to" in query:
                        table = sheet.compare(
                            json.loads(self.read_json("/compare", params)))
                    else:
                        # `day` goes to sheet.day alone: asked of the
                        # report, it drops every other day, and the
                        # change column has no day before to compare with.
                        report = {k: v for k, v in params.items()
                                  if k not in ("day", "boss")}
                        data = json.loads(self.read_json("/report", report))
                        number = int(params["day"]) if "day" in params \
                            else None
                        if "boss" in params:
                            table = sheet.boss(data, params["boss"], number)
                        elif number is not None:
                            table = sheet.day(data, number)
                        else:
                            table = sheet.season(data)
            except (HistoryError, ValueError) as exc:
                print(exc, file=sys.stderr)
                return self.reply(404, "not found\n")
            if path == "/card.png":
                try:
                    image = cached_png(table)
                except card.CardError as exc:
                    print(exc, file=sys.stderr)
                    return self.reply(500, "card rendering unavailable\n")
                return self.reply(200, image, "image/png",
                                  headers=card.CACHED if public else PRIVATE)
            configured = os.environ.get("RAID_PUBLIC_URL")
            base = (configured
                    or f"https://{self.headers.get('Host', 'localhost')}"
                    ).rstrip("/")
            headers = card.CACHED if public else PRIVATE
            if public and not configured:
                headers += (("Vary", "Host"),)
            return self.reply(200, card.page(table, base, params),
                              "text/html", headers=headers)

        def log_message(self, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    """A server with a fixed number of request threads."""

    max_threads = 32
    SLOT_TIMEOUT = 1

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = threading.BoundedSemaphore(self.max_threads)

    def process_request(self, request, client_address):
        if not self._slots.acquire(timeout=self.SLOT_TIMEOUT):
            # No thread for this one: the alternative is blocking the accept
            # loop, which would also stop shutdown().
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def remarks_on():
    """RAID_REMARKS=1 adds the union leader's remarks to the day 2 sheet."""
    return os.environ.get("RAID_REMARKS") == "1"


def _token(name):
    value = os.environ.get(name, "")
    if not value or not value.isascii() or not value.isprintable() \
            or any(char.isspace() for char in value):
        raise SystemExit(f"error: set {name} to a printable ASCII token")
    return value


def main():
    write_token = _token("RAID_WRITE_TOKEN")
    read_token = _token("RAID_READ_TOKEN")
    if write_token == read_token:
        raise SystemExit("RAID_WRITE_TOKEN and RAID_READ_TOKEN must differ")
    path = os.environ.get("RAID_DB", "")
    if not path.strip():
        raise SystemExit("error: set RAID_DB")
    # Handlers run in other threads; the lock serialises every use.
    store = Store(path, threads=True)
    handler = make_handler(store, threading.Lock(), write_token, read_token)
    Server(("0.0.0.0", 8080), handler).serve_forever()


if __name__ == "__main__":
    main()
