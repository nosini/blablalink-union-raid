# SPDX-License-Identifier: AGPL-3.0-or-later

"""Turn the Union Raid API data into per-member, per-run damage.

The API returns one row per run in `participate_data`; the website groups
them by member the same way (its shiftyspad union raid page).
"""

from dataclasses import dataclass, field
import math


class DataError(ValueError):
    """The input isn't Union Raid data."""


@dataclass
class Run:
    day: int            # 1-based, the API counts from 0
    number: int         # 1-based run of this member on this day
    difficulty: int
    level: int
    boss_id: int
    boss_name: str
    step: int
    damage: int
    final_hit: bool
    squad: list = field(default_factory=list)  # [{slot, tid, costume_id, lv, combat}]
    elements: list = field(default_factory=list)
    boss_icon: str = ""
    monster_model_id: int = 0


@dataclass
class Member:
    openid: str
    nickname: str
    runs: list = field(default_factory=list)

    @property
    def total(self):
        return sum(run.damage for run in self.runs)

    @property
    def level(self):
        """Highest character level in the member's squads, 0 if unknown.

        The squad characters share one level (the sync level), so this is the
        member's level.
        """
        levels = []
        for run in self.runs:
            for character in run.squad:
                if not isinstance(character, dict):
                    continue
                try:
                    level = _int(character.get("lv"))
                except DataError:
                    continue
                if level > 0:
                    levels.append(level)
        return max(levels, default=0)

    def day_runs(self, day):
        return [run for run in self.runs if run.day == day]

    def day_total(self, day):
        return sum(run.damage for run in self.day_runs(day))


INT64_MIN = -2**63
INT64_MAX = 2**63 - 1


def _int(value):
    if isinstance(value, bool):
        raise DataError("a boolean where a number was expected")
    if isinstance(value, float) and not math.isfinite(value):
        raise DataError("a non-finite number")
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not INT64_MIN <= number <= INT64_MAX:
        raise DataError("a number outside the 64-bit integer range")
    return number


def _bool(value):
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false")
    return bool(value)


def _squad(value):
    if not isinstance(value, list):
        return []
    return [entry for entry in value if isinstance(entry, dict)]


def _ints(value):
    """A list of ints from a list or a single value (the API sends a list)."""
    if value is None or value == "":
        return []
    return [_int(v) for v in (value if isinstance(value, list) else [value])]


def _text(value, field):
    """Reject text that cannot be stored as UTF-8 (lone surrogates)."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise DataError(f"{field} contains an unencodable character") from exc
    return value


def _encodable(text):
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def boss_name(localvalues, lang="en"):
    if isinstance(localvalues, dict):
        for key in (lang, "en"):
            value = localvalues.get(key)
            if isinstance(value, str) and value:
                return value
    return "Unknown Boss"


FETCH_KEYS = ("GetUnionRaidData", "GetUnionRaidDataOfGuildSeason")


def find_rows(data):
    """Return the `participate_data` list from an API response or its data."""
    if isinstance(data, dict):
        if isinstance(data.get("participate_data"), list):
            return data["participate_data"]
        if isinstance(data.get("data"), dict):
            return find_rows(data["data"])
        for key in FETCH_KEYS:
            if isinstance(data.get(key), dict):
                return find_rows(data[key])
    raise DataError("no 'participate_data' list found; expected the response "
                    "of GetUnionRaidData or GetUnionRaidDataOfGuildSeason")


def parse(data, lang="en"):
    """Group the runs by member. Members are sorted by total damage."""
    members = {}
    per_day = {}
    for row in find_rows(data):
        if not isinstance(row, dict):
            raise DataError("participate_data rows must be objects")
        openid = row.get("openid")
        if isinstance(openid, int) and not isinstance(openid, bool):
            openid = str(openid)
        if not isinstance(openid, str) or not openid.strip():
            raise DataError("every run needs a non-empty openid")
        openid = _text(openid, "openid")
        if openid.startswith("~"):
            raise DataError("an openid can't start with '~'")
        nickname = row.get("nickname")
        if isinstance(nickname, str):
            _text(nickname, "nickname")
        member = members.get(openid)
        if member is None:
            member = members[openid] = Member(
                openid, nickname if isinstance(nickname, str) and nickname
                else "Player")
        elif isinstance(nickname, str) and nickname:
            member.nickname = nickname
        raw_day = _int(row.get("day"))
        if not 0 <= raw_day < 2**31:
            raise DataError("day is outside the supported range")
        day = raw_day + 1
        run_boss_name = _text(boss_name(row.get("name_localvalues"), lang),
                              "boss name")
        icon = _text(str(row.get("icon_id") or ""), "boss icon")
        number = per_day[openid, day] = per_day.get((openid, day), 0) + 1
        member.runs.append(Run(
            day=day,
            number=number,
            difficulty=_int(row.get("difficulty")),
            level=_int(row.get("level")),
            boss_id=_int(row.get("boss_id")),
            boss_name=run_boss_name,
            step=_int(row.get("step")),
            damage=_int(row.get("total_damage")),
            final_hit=_bool(row.get("is_final_hit")),
            squad=_squad(row.get("squad")),
            elements=_ints(row.get("element_id")),
            boss_icon=icon,
            monster_model_id=_int(row.get("monster_model_id")),
        ))
    for member in members.values():
        if not INT64_MIN <= member.total <= INT64_MAX:
            raise DataError("a member's total damage is outside the 64-bit "
                            "integer range")
    if not INT64_MIN <= sum(m.total for m in members.values()) <= INT64_MAX:
        raise DataError("the season's total damage is outside the 64-bit "
                        "integer range")
    return sorted(members.values(),
                  key=lambda m: (-m.total, m.nickname, m.openid))


MAX_ROSTER = 100        # a union has at most 32 members
ROSTER_NAME_CHARS = 64


def roster(response):
    """[(member_id, nickname)] from a GetGuildMembers response, or None
    when it has no usable member list."""
    data = response.get("data") if isinstance(response, dict) else None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    found = {}
    for item in items[:MAX_ROSTER]:
        if not isinstance(item, dict):
            continue
        member_id, nickname = item.get("member_id"), item.get("nickname")
        if isinstance(member_id, bool) \
                or not isinstance(member_id, (str, int)) \
                or not str(member_id).strip():
            continue
        member_id = str(member_id).strip()[:64]
        nickname = nickname[:ROSTER_NAME_CHARS] \
            if isinstance(nickname, str) else ""
        # "~" starts the server's keys of members without runs
        if member_id.startswith("~") or not _encodable(member_id):
            continue
        found[member_id] = nickname if _encodable(nickname) else ""
    return sorted(found.items()) or None


def days(members):
    return sorted({run.day for member in members for run in member.runs})
