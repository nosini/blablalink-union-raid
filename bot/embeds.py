# SPDX-License-Identifier: AGPL-3.0-or-later

"""Discord embeds built from the raid server's JSON.

The ranking rows come from `blablalink_union_raid.sheet`; this module only
paints them as ANSI-coloured text and wraps them in embeds.
"""

import re

import discord

from blablalink_union_raid import characters, sheet
from blablalink_union_raid.text import plain

COLOUR = discord.Colour(0xF2A900)
TITLE_LIMIT = 256
DESC_LIMIT = 4096
TOTAL_LIMIT = 6000

# The ranking rules live in the shared module; these stay as its aliases.
Empty = sheet.Empty
short = sheet.short
change = sheet.change
counts = sheet.counts
remark = sheet.remark
day_ranking = sheet.day_ranking
last_day = sheet.last_day
SHEET = sheet.SHEET
SHEET_LEFT = sheet.SHEET_LEFT

ESC = "\u001b"
RESET = f"{ESC}[0m"
ANSI = {"green": 32, "red": 31, "yellow": 33, "blue": 34, "grey": 30}
NAME_WIDTH = 12


def paint(text, colour):
    return f"{ESC}[0;{ANSI[colour]}m{text}{RESET}" if colour else text


def clean(text, width=None):
    """One printable line of text other players control, cut to width."""
    text = plain(str(text))
    return text if width is None else text[:width]


MARKDOWN = re.compile(r"([\\*_~`|\[\]()<>#-])")


def embed_text(text, width=None):
    """Plain text with Discord Markdown escaped, cut to width."""
    text = MARKDOWN.sub(r"\\\1", clean(text))
    if width is not None and len(text) > width:
        text = text[:width]
        while (len(text) - len(text.rstrip("\\"))) % 2:
            text = text[:-1]
    return text


def gone_text(names, limit=1024):
    """Leavers as one escaped field value, without splitting an escape."""
    value = ""
    for name in names:
        piece = embed_text(name, limit)
        extra = piece if not value else ", " + piece
        if len(value) + len(extra) > limit:
            break
        value += extra
    return value


def clip(text, width=NAME_WIDTH):
    text = clean(text).replace("`", "'")
    return text if len(text) <= width else text[:width - 1] + "…"


def table_lines(header, left, rows):
    """(header line, row lines) of a monospace table with coloured cells.

    Each row is (cells, colours per cell); widths come from the plain text.
    """
    cells = [[clean(c).replace("`", "'") for c in header]] \
        + [[clean(c).replace("`", "'") for c in r[0]] for r in rows]
    widths = [max(len(row[i]) for row in cells) for i in range(len(header))]

    def line(texts, colours):
        out = []
        for i, (text, width) in enumerate(zip(texts, widths)):
            padded = text.ljust(width) if i in left else text.rjust(width)
            out.append(paint(padded, colours[i] if colours else None))
        return "  ".join(out).rstrip()
    return line(cells[0], None), [line(t, r[1])
                                  for t, r in zip(cells[1:], rows)]


def block(header, left, rows):
    head, body = table_lines(header, left, rows)
    return "```ansi\n" + "\n".join([head] + body) + "\n```"


def grid(title, intro, header, left, rows, footer, reserve=0):
    """The table as embeds, split into complete code blocks as needed.

    `reserve` is for text added to the last embed after this, such as the
    leaver field; it comes out of the message's 6000 character budget.
    """
    title, footer = embed_text(title, TITLE_LIMIT), clean(footer, 2048)
    intro = plain(intro).strip()
    intro = f"{intro}\n" if intro else ""
    head, body = table_lines(header, left, rows)
    fence = len("```ansi\n\n```")
    budget = TOTAL_LIMIT - len(title) - len(footer) - reserve
    margin = len("…and 999 more") + 1

    def length(chunk, first):
        return (len(intro) if first else 0) + fence \
            + len("\n".join([head] + chunk))

    chunks, current = [], []
    used, index = 0, 0
    while index < len(body):
        first = not chunks
        candidate = current + [body[index]]
        cost = length(candidate, first)
        if cost > DESC_LIMIT:
            if current:
                used += length(current, first)
                chunks.append(current)
                current = []
                continue
            index += 1          # a single row wider than an embed
            continue
        if used + cost + margin > budget:
            break
        current = candidate
        index += 1
    if index < len(body):
        hidden = len(body) - sum(len(chunk) for chunk in chunks) - len(current)
        while True:
            more = f"…and {hidden} more"
            first = not chunks
            candidate = current + [more]
            cost = length(candidate, first)
            if cost <= DESC_LIMIT and used + cost <= budget:
                current = candidate
                break
            if not current and chunks:
                popped = chunks.pop()
                used -= length(popped, not chunks)
                current = popped
                continue
            if not current:
                break
            current = current[:-1]
            hidden += 1
    if current:
        chunks.append(current)
    if not chunks:
        chunks.append([])
    result = []
    for i, chunk in enumerate(chunks):
        text = "\n".join([head] + chunk)
        result.append(discord.Embed(
            title=title if i == 0 else None,
            description=(intro if i == 0 else "") + f"```ansi\n{text}\n```",
            colour=COLOUR))
    result[-1].set_footer(text=footer)
    return result


def _grid(table, reserve=0):
    """A sheet as embeds, with the IGN column clipped to fit the block."""
    ign = table.header.index("IGN") if "IGN" in table.header else None
    rows = [(( [clip(cell) if i == ign else cell
                for i, cell in enumerate(cells)], colours))
            for cells, colours in table.rows]
    return grid(table.title, f"{table.intro}\n", table.header, table.left,
                rows, table.footer, reserve)


def day(data, number):
    """One day, with the change since the day before."""
    return _grid(sheet.day(data, number))


def season(data):
    """The season's last day, compared with the same day of the season before."""
    return _grid(sheet.season(data))


def boss(data, name, number=None):
    """Each member's damage per hit on one boss."""
    return _grid(sheet.boss(data, name, number))


HISTORY = ["Season", "#", "Att", "Dmg (M)", "Chg", "Remark"]
HISTORY_LEFT = {0, 4, 5}
SEASONS_SHOWN = 12


def _key(name):
    return name.strip().casefold()


def named(name):
    """A season's history entries of the member with that name, ignoring
    case and surrounding spaces."""
    wanted = _key(name)
    return lambda members: [m for m in members if _key(m["member"]) == wanted]


def _same_id(one, other):
    """Two openids of one member: a member list id is the last part of the
    openid. Made-up keys (`~…`) of members without runs match exactly."""
    if one.startswith("~") or other.startswith("~"):
        return one == other
    return one.split("-")[-1] == other.split("-")[-1]


def owner(m):
    """A season's history entries of member `m`: by openid, or in a season
    without it by nickname, when only one member has that nickname."""
    def pick(members):
        found = [e for e in members if _same_id(e["openid"], m["openid"])]
        if found:
            return found
        found = [e for e in members if _key(e["member"]) == _key(m["member"])]
        return found if len(found) == 1 else []
    return pick


def season_results(data, pick):
    """A member's final-day result in each stored season they appear in,
    oldest first; `pick` finds their entries among a season's members.

    The rank is the one the season sheet shows for the season's last day,
    and the change is against the season stored just before. As on the
    sheet, the leader's own remark of a member without runs shows on day 2
    only.
    """
    results, before = [], None
    for season in data["seasons"]:
        members = season["members"]
        number = last_day(members)
        played, full = day_ranking(members, number) if number else ([], 0)
        found = pick(members)
        mine = {id(m) for m in found}
        own = next((m["remark"] for m in found if m.get("remark")), None)
        if number != sheet.HARD_DAY:
            own = None
        hit = next(((rank, entry, m.get("remark")) for rank, m, entry
                    in sheet._ranked(played, full) if id(m) in mine), None)
        if found:
            attempts, _ = counts(hit[1]) if hit else (0, 0)
            results.append({
                "season": season["name"], "full": full,
                "rank": hit[0] if hit else None, "attempts": attempts,
                "damage": hit[1]["total"] if hit else 0,
                "remark": remark(hit[1], number, data.get("remarks", False),
                                 hit[2])
                if hit else (own, "yellow") if own else ("No runs", "red"),
                "before": before})
        before = hit[0] if hit else None
    return results


def history_table(results):
    """(intro, rows newest first) of a member's season results."""
    rows = []
    for r in reversed(results):
        if r["rank"] is None or r["before"] is None:
            sign, colour = "-", "grey"
        else:
            sign, colour = change(r["before"], r["rank"])
        missed = r["attempts"] < r["full"]
        rows.append((
            [clip(r["season"]), r["rank"] or "-", f"{r['attempts']}/{r['full']}",
             r["damage"] // 10**6, sign, r["remark"][0]],
            [None, None, "red" if missed else None, None, colour,
             r["remark"][1]]))
    ranked = [r for r in results if r["rank"]]
    intro = f"**{len(results)} seasons**"
    if ranked:
        best = min(ranked, key=lambda r: r["rank"])
        average = sum(r["rank"] for r in ranked) / len(ranked)
        intro += (f" · best rank {best['rank']} "
                  f"({embed_text(best['season'], 64)}) "
                  f"· average {average:.1f}")
    return intro, rows


def history(data, name):
    """One member's final-day result in each season, newest first, found
    by name, ignoring case."""
    results = season_results(data, named(name))
    if not results:
        raise Empty(f"No Union Raid member named {plain(name.strip())!r} "
                    "found. Set your server nickname to your in-game name "
                    "and try again.")
    intro, rows = history_table(results)
    return grid(f"{clip(name.strip(), 32)} · Union Raid history", intro + "\n",
                HISTORY, HISTORY_LEFT, rows[:SEASONS_SHOWN],
                "Rank on each season's final day · matched on your nickname")


RUNS = ["Day", "Run", "Boss", "Dmg (M)", ""]
RUNS_LEFT = {2, 4}
BOSS_WIDTH = 22
MAX_RUNS = 30
TEAM_WIDTH = 36     # a team line, indent included: fits a phone's code block
FEW_SEASONS = 4     # history rows kept before runs are dropped to fit
BOLD = f"{ESC}[1m"
FINISHER = "Fin"


def team_lines(squad, names, width=TEAM_WIDTH):
    """A run's squad as indented lines of names, broken between names so
    Discord never has to break one; [] without a squad."""
    found = [clip(name, width - 2)
             for name in characters.team(squad or [], names or {})]
    lines, line = [], ""
    for i, name in enumerate(found):
        piece = name + ("," if i < len(found) - 1 else "")
        if line and len(line) + 1 + len(piece) > width - 2:
            lines.append(line)
            line = piece
        else:
            line = f"{line} {piece}" if line else piece
    if line:
        lines.append(line)
    return [f"  {line}" for line in lines]


def runs_block(rows, teams):
    """The runs table, each run in bold with its team on the lines below.

    `rows` are plain cells; a run that finished off the boss ends in
    FINISHER, painted blue."""
    head, body = table_lines(RUNS, RUNS_LEFT, [(cells, None)
                                               for cells in rows])
    lines = [head]
    for line, team in zip(body, teams):
        if line.endswith(FINISHER):
            line = line[:-len(FINISHER)] + f"{ESC}[1;{ANSI['blue']}m" \
                + FINISHER
        lines.append(f"{BOLD}{line}{RESET}")
        lines.extend(team)
    return "```ansi\n" + "\n".join(lines) + "\n```"


def member(data, past=None, names=None):
    """Up to three matching members: their runs in the season with the team
    of each run, and their result in every stored season (`past`, the
    /history JSON) as `/raid me` shows it. `names` maps a character tid to
    its name."""
    members = data["members"]
    if not members:
        raise Empty("No member matches that name.")
    compared = data["compared_with"]
    footer = f"Updated {data['ingested_at']}"
    if len(members) > 3:
        footer += f" · {len(members)} match, showing 3: be more specific"
    footer = clean(footer, 2048)
    total_budget = TOTAL_LIMIT - len(footer)
    result = []
    for index, m in enumerate(members[:3], 1):
        previous = m.get("previous") or {}
        rank = m.get("rank") or index
        if not m["days"]:          # a remark of the leader's, without runs
            rank, sign, colour = "-", "-", "grey"
        elif compared and previous.get("rank"):
            sign, colour = change(previous["rank"], rank)
        elif compared:
            sign, colour = "New!", "yellow"
        else:
            sign, colour = "-", "grey"
        attempts, finishers = counts(m)
        if finishers:
            note, tint = f"Finisher x{finishers}", "blue"
        elif m["days"]:
            note, tint = "", None
        elif m.get("remark") and data.get("last_day") == sheet.HARD_DAY:
            # as on the sheet: the leader's own remark is for day 2
            note, tint = m["remark"], "yellow"
        else:
            note, tint = "No runs", "red"
        summary = block(SHEET, SHEET_LEFT, [(
            [rank, clip(m["member"]), attempts, m["total"] // 10**6, sign,
             note], [None, None, None, None, colour, tint])])
        runs = [r for entry in m["days"].values() for r in entry["runs"]]
        rows = [[day, r["run"], clip(r["boss"], BOSS_WIDTH),
                 r["damage"] // 10**6, FINISHER if r["final_hit"] else ""]
                for day, entry in m["days"].items() for r in entry["runs"]]
        teams = [team_lines(r.get("squad"), names) for r in runs]
        intro, seasons = history_table(season_results(past, owner(m))) \
            if past else ("", [])
        title = embed_text(f"{m['member']} · {data['season']}", TITLE_LIMIT)
        remaining = total_budget - sum(len(e) for e in result)
        allowed = min(DESC_LIMIT, remaining - len(title))
        if allowed <= 0:
            break

        def text(shown, kept):
            out = f"Lv {m['level']}\n" if m.get("level") else ""
            out += summary
            if rows and shown:
                out += "\n" + runs_block(rows[:shown], teams[:shown])
            if len(rows) > shown:
                out += f"\n…and {len(rows) - shown} more runs"
            if seasons:
                out += f"\n**History** (each season's final day) · {intro}"
                if kept:
                    out += "\n" + block(HISTORY, HISTORY_LEFT,
                                        seasons[:kept])
                if len(seasons) > kept:
                    out += f"\n…and {len(seasons) - kept} more seasons"
            return out

        # Cut the history down to a few seasons, then the runs, then the
        # rest of the history, until the member fits.
        shown = min(len(rows), MAX_RUNS)
        kept = min(len(seasons), SEASONS_SHOWN)
        while True:
            description = text(shown, kept)
            if len(description) <= allowed:
                break
            if kept > FEW_SEASONS:
                kept -= 1
            elif shown:
                shown -= 1
            elif kept:
                kept -= 1
            else:
                break
        if len(description) > allowed:
            break
        result.append(discord.Embed(title=title, description=description,
                                    colour=COLOUR))
    if not result:
        raise Empty("No member fits in one message.")
    if len(members) > 3:
        footer = footer.replace("showing 3", f"showing {len(result)}")
    result[-1].set_footer(text=footer)
    return result


def compare(data):
    table = sheet.compare(data)
    gone = gone_text(table.gone) if table.gone else ""
    reserve = len("No runs this season") + len(gone) if gone else 0
    result = _grid(table, reserve)
    if gone:
        result[-1].add_field(name="No runs this season", value=gone,
                             inline=False)
    return result
