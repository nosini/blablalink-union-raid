# SPDX-License-Identifier: AGPL-3.0-or-later

"""The union leader's sheet: the ranking rows every renderer shows.

The bot turns these rows into ANSI-coloured text; the card page renders
them as PNG images for Discord link previews. Both read the same rows from
here, so the ranking rules live in exactly one place.

The input is the JSON the server's GET endpoints produce (`report` and
`compare` with `?format=json`), the same the bot fetches.

Rows are `(cells, colours per cell)`, where a colour is one of the keys of
`COLOURS` in `card.py` or None for the default. `intro` is one markdown
line; the plain-text renderers drop the markup.
"""

from dataclasses import dataclass, field

from .text import plain


class Empty(ValueError):
    """Nothing to show; the message is for the user."""


SHEET = ["#", "IGN", "Att", "Dmg (M)", "Chg", "Remark"]
SHEET_LEFT = {1, 4, 5}
COMPARE = ["#", "IGN", "Dmg (M)", "Chg", "Δ (M)", "Remark"]
COMPARE_LEFT = {1, 3, 5}


@dataclass
class Sheet:
    title: str
    intro: str            # one markdown line, shown above the table
    header: list
    left: set            # column indexes aligned to the left
    rows: list            # [(cells, colours per cell)]
    footer: str
    gone: list = field(default_factory=list)  # compare: who has no runs


def short(n):
    for size, unit, digits in ((10**9, "B", 2), (10**6, "M", 1),
                               (10**3, "K", 0)):
        if abs(n) >= size:
            return f"{n / size:.{digits}f}{unit}"
    return str(n)


def change(previous, current):
    """('↑2', 'green') for a move up, comparing two ranks; None: no earlier."""
    if previous is None:
        return "-", "grey"
    if current < previous:
        return f"↑{previous - current}", "green"
    if current > previous:
        return f"↓{current - previous}", "red"
    return "-", "grey"


HARD_DAY = 2          # day 2 is hard mode, the last day of a season
FULL_RUNS = 3         # attempts each member has on a day
BLUNDER_PERCENT = 50  # a run below this share of the member's best


def remarks(entry):
    """The union leader's remarks on a member's day 2: 'Blundered' for a
    run far below their best (a quit match), 'Did not finish attempt' for
    missed attempts, 'Naisu Gemmu' otherwise.

    A run that finished off a boss can be short for a good reason, so only
    runs without the final hit count towards Blundered.
    """
    found = []
    damage = [r["damage"] for r in entry["runs"] if not r["final_hit"]]
    best = max(damage, default=0)
    if best > 0 and any(d * 100 < best * BLUNDER_PERCENT for d in damage):
        found.append("Blundered")
    if len(entry["runs"]) < FULL_RUNS:
        found.append("Did not finish attempt")
    return found or ["Naisu Gemmu"]


def remark(entry, number, judged, own=None):
    """(text, colour) of the Remark column for a day entry; `judged` adds
    the leader's remarks on day 2 (the server's RAID_REMARKS). `own`, a
    remark the leader set by hand, takes their place on day 2, whether or
    not `judged` is set."""
    _, finishers = counts(entry)
    if own and number == HARD_DAY:
        found, colour = [own], "yellow"
    else:
        found = remarks(entry) if judged and number == HARD_DAY else []
        if not found:
            colour = "blue" if finishers else None
        else:
            colour = "green" if found == ["Naisu Gemmu"] else "red"
    if finishers:
        found.append(f"Finisher x{finishers}")
    return ", ".join(found), colour


def counts(entry_or_member):
    """(attempts, finishing blows) of a day entry or of a member's season."""
    entries = entry_or_member["days"].values() if "days" in entry_or_member \
        else [entry_or_member]
    runs = [r for e in entries for r in e["runs"]]
    return len(runs), sum(1 for r in runs if r["final_hit"])


def day_ranking(members, number):
    """[(member, entry)] best first, and the attempts that count as full.

    Members who made every attempt come first, then the others, each by
    damage: the order the union leader's sheet uses.
    """
    key = str(number)
    played = [(m, m["days"][key]) for m in members if key in m["days"]]
    full = min(3, max((len(e["runs"]) for _, e in played), default=0))
    played.sort(key=lambda p: (len(p[1]["runs"]) < full, -p[1]["total"],
                               p[0]["member"], p[0]["openid"]))
    return played, full


def _day_key(entry, full):
    return len(entry["runs"]) < full, -entry["total"]


def _ranked(played, full):
    """[(rank, member, entry)] in sheet order, with ties sharing a rank."""
    ranked = []
    rank = 0
    previous = None
    for position, (member, entry) in enumerate(played, 1):
        key = _day_key(entry, full)
        if previous is None or key != previous:
            rank = position
        ranked.append((rank, member, entry))
        previous = key
    return ranked


def ranks(members, number):
    """openid -> rank of a day, in the order the sheet uses."""
    played, full = day_ranking(members, number)
    return {m["openid"]: rank for rank, m, _ in _ranked(played, full)}


def last_day(members):
    return max((int(d) for m in members for d in m["days"]), default=0)


def _day_sheet(data, number, before, note):
    """The sheet for one day; `before` maps openid to an earlier rank.

    With nothing to compare against (None or empty) every change is '-'.
    """
    played, full = day_ranking(data["members"], number)
    if not played:
        raise Empty(f"No runs on day {number} of {data['season']}.")
    rows = []
    for rank, m, entry in _ranked(played, full):
        attempts, _ = counts(entry)
        text, tint = remark(entry, number, data.get("remarks", False),
                            m.get("remark"))
        if not before:
            sign, colour = "-", "grey"
        elif m["openid"] not in before:
            sign, colour = "New!", "yellow"
        else:
            sign, colour = change(before[m["openid"]], rank)
        rows.append(([rank, m["member"], f"{attempts}/{full}",
                      entry["total"] // 10**6, sign, text],
                     [None, None, "red" if attempts < full else None, None,
                      colour, tint]))
    # Members without runs that day: from the union's member list, with
    # runs on another day, or with a remark of the leader's own.
    missing = sorted((m for m in data["members"]
                      if str(number) not in m["days"]),
                     key=lambda m: (m["member"].casefold(), m["openid"]))
    for m in missing:
        own = m.get("remark") if number == HARD_DAY else None
        rows.append((["-", m["member"], f"0/{full}", 0, "-",
                      own or "No runs"],
                     [None, None, "red", None, "grey",
                      "yellow" if own else "red"]))
    total = sum(e["total"] for _, e in played)
    intro = f"**Day total** {short(total)} · {len(played)} members"
    if missing:
        intro += f" · {len(missing)} without runs"
    footer = f"Updated {data['ingested_at']}"
    if note:
        footer += f" · changes against {note}"
    return Sheet(f"Union Raid · {data['season']} · day {number}", intro,
                 SHEET, SHEET_LEFT, rows, footer)


def day(data, number):
    """One day, with the change since the day before."""
    before = ranks(data["members"], number - 1) if number > 1 else None
    return _day_sheet(data, number, before,
                     f"day {number - 1}" if before else "")


def season(data):
    """The season's last day, compared with the same day of the season before."""
    number = last_day(data["members"])
    if not number:
        raise Empty("That season has no runs.")
    previous = data["compared_with"]
    before = ranks(data["previous_members"], number) if previous else None
    return _day_sheet(data, number, before,
                     f"{previous} day {number}" if before else "")


BOSS = ["#", "IGN", "Hits", "Avg (M)", "Best (M)", "Total (M)"]
BOSS_LEFT = {1}


def boss_days(members):
    """{boss name: sorted days it was fought on} of a season's report JSON."""
    found = {}
    for m in members:
        for number, entry in m["days"].items():
            for r in entry["runs"]:
                if r.get("boss"):
                    found.setdefault(r["boss"], set()).add(int(number))
    return {name: sorted(numbers) for name, numbers in found.items()}


def find_boss(members, wanted, season=""):
    """The boss name `wanted` means: the name itself, ignoring case, or a
    part that only one boss's name contains."""
    names = sorted(boss_days(members), key=str.casefold)
    key = wanted.strip().casefold()
    exact = [n for n in names if n.casefold() == key]
    if exact:
        return exact[0]
    partial = [n for n in names if key and key in n.casefold()]
    if len(partial) == 1:
        return partial[0]
    where = f" in {season}" if season else ""
    if not names:
        raise Empty(f"No boss was fought{where}.")
    listed = ", ".join(plain(n) for n in (partial or names))
    if partial:
        raise Empty(f"{plain(wanted.strip())!r} matches several bosses"
                    f"{where}: {listed}.")
    raise Empty(f"No boss named {plain(wanted.strip())!r}{where}. "
                f"Bosses: {listed}.")


def boss(data, wanted, number=None):
    """Each member's damage per hit on one boss on one day.

    Without `number`, the last day the boss was fought: normal and hard
    mode do very different damage, so days are never mixed. The average
    leaves out hits that finished off the boss, since those end when the
    boss's health runs out; a member with only finishing hits gets the
    average of those, in grey. Best and Total count every hit.
    """
    name = find_boss(data["members"], wanted, data["season"])
    fought = boss_days(data["members"])[name]
    if number is None:
        number = fought[-1]
    if number not in fought:
        raise Empty(f"No hits on {plain(name)} on day {number} of "
                    f"{data['season']}; it was fought on day "
                    + ", ".join(map(str, fought)) + ".")
    played = []
    for m in data["members"]:
        entry = m["days"].get(str(number))
        hits = [r for r in entry["runs"] if r.get("boss") == name] \
            if entry else []
        if not hits:
            continue
        damage = [r["damage"] for r in hits]
        normal = [r["damage"] for r in hits if not r["final_hit"]]
        basis = normal or damage
        played.append((m, hits, sum(basis) // len(basis), max(damage),
                       sum(damage), not normal))
    played.sort(key=lambda p: (-p[2], -p[4], p[0]["member"], p[0]["openid"]))
    rows, rank, previous = [], 0, None
    for position, (m, hits, average, best, total, only_final) \
            in enumerate(played, 1):
        if average != previous:
            rank = position
        previous = average
        finishers = sum(1 for r in hits if r["final_hit"])
        rows.append(([rank, m["member"], len(hits), average // 10**6,
                      best // 10**6, total // 10**6],
                     [None, None, "blue" if finishers else None,
                      "grey" if only_final else None, None, None]))
    total = sum(p[4] for p in played)
    count = sum(len(p[1]) for p in played)
    intro = (f"**Boss total** {short(total)} · {len(played)} members · "
             f"{count} hits")
    footer = (f"Updated {data['ingested_at']} · Avg leaves out finishing "
              "hits (Hits in blue)")
    others = [d for d in fought if d != number]
    if others:
        footer += " · also fought on day " + ", ".join(map(str, others))
    return Sheet(f"Union Raid · {data['season']} · day {number} · {name}",
                 intro, BOSS, BOSS_LEFT, rows, footer)


def compare(data):
    """Rank changes between two seasons, from the compare endpoint's JSON."""
    rows, gone = [], []
    for m in data["members"]:
        if m["rank"] is None:
            gone.append(f"{m['member']} (was #{m['prev_rank']})")
            continue
        if m["prev_rank"]:
            sign, colour = change(m["prev_rank"], m["rank"])
            millions = (m["delta"] // 10**6 if m["delta"] >= 0
                        else -((-m["delta"]) // 10**6))
            delta = f"{millions:+}" if millions else "0"
        else:
            sign, colour, delta = "New!", "yellow", ""
            millions = 0
        gain = m["level_change"]
        remark = f"Lv {m['level']}" + (f" ({gain:+})" if gain else "") \
            if m["level"] else ""
        rows.append(([m["rank"], m["member"], m["total"] // 10**6, sign,
                      delta, remark],
                     [None, None, None, colour,
                      "green" if millions > 0 else
                      "red" if millions < 0 else None, None]))
    if not rows:
        raise Empty("Neither season has runs.")
    total = sum(m["total"] for m in data["members"])
    return Sheet(f"Union Raid · {data['from']} → {data['to']}",
                 f"**Union total** {short(total)}", COMPARE, COMPARE_LEFT,
                 rows, "Change is against the earlier season", gone)
