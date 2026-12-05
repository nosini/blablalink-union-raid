# SPDX-License-Identifier: AGPL-3.0-or-later

"""Discord bot: slash commands that show the data held by the raid server.

Needs DISCORD_TOKEN, RAID_URL and RAID_READ_TOKEN. It connects out to Discord,
so it needs no open port.

RAID_STYLE picks what `/raid day`, `/raid season`, `/raid boss` and
`/raid compare` send:

- `ansi` (the default): the table as coloured text.
- `image`: the sheet as one PNG image attached to the message, which fits a
  phone where the text tables wrap. Needs the server's Pillow.
- `both`: the coloured text and the image.
- `card`: a link to the server's card page, whose preview shows the image
  too. Needs RAID_PUBLIC_URL, the server's public address, and the
  server's RAID_PUBLIC_CARD=1 so Discord's crawler can read the page.

Member views stay coloured text in every style.
"""

import asyncio
import hashlib
import io
import json
import os
import sys
import traceback
from urllib.parse import urlencode, urlsplit

import aiohttp
import discord
from discord import app_commands

from blablalink_union_raid import characters, sheet

import embeds

GENERIC = "the raid server is not available"


def settings():
    """(RAID_STYLE, RAID_PUBLIC_URL), with blank values treated as unset."""
    style = (os.environ.get("RAID_STYLE") or "").strip().lower() or "ansi"
    public = (os.environ.get("RAID_PUBLIC_URL") or "").strip().rstrip("/")
    return style, public


# Compose hands an unset RAID_STYLE over as "": treat empty as unset.
STYLE, PUBLIC = settings()


def required(name):
    value = (os.environ.get(name) or "").strip()
    if not value:
        raise SystemExit(f"error: {name} is not set")
    return value


def check_address(name, value):
    """A bare http(s) server address without credentials or extra parts."""
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value) \
            or "?" in value or "#" in value:
        raise SystemExit(f"{name} must be an http:// or https:// address "
                         "without spaces, a query or a fragment")
    try:
        parts = urlsplit(value)
    except ValueError:
        raise SystemExit(f"{name} is not a valid address") from None
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None):
        raise SystemExit(f"{name} must be an http:// or https:// address "
                         "without credentials")
    try:
        parts.port
    except ValueError:
        raise SystemExit(f"{name} has an invalid port") from None


def check_settings():
    for name in ("DISCORD_TOKEN", "RAID_READ_TOKEN", "RAID_URL"):
        required(name)
    check_address("RAID_URL", required("RAID_URL"))
    if STYLE not in ("ansi", "image", "card", "both"):
        raise SystemExit(f"RAID_STYLE must be ansi, image, card or both, "
                         f"not {STYLE!r}")
    if PUBLIC:
        check_address("RAID_PUBLIC_URL", PUBLIC)
    if STYLE == "card" and not PUBLIC:
        raise SystemExit("RAID_STYLE=card needs RAID_PUBLIC_URL")


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.none(),
                         allowed_mentions=discord.AllowedMentions.none())
        self.tree = app_commands.CommandTree(self)
        self.http_session = None

    async def setup_hook(self):
        self.http_session = aiohttp.ClientSession(
            required("RAID_URL").rstrip("/"),
            headers={"Authorization": f"Bearer {required('RAID_READ_TOKEN')}"},
            timeout=aiohttp.ClientTimeout(total=30))
        await self.tree.sync()

    async def close(self):
        if self.http_session:
            await self.http_session.close()
        await super().close()


bot = Bot()
raid = app_commands.Group(name="raid", description="Union Raid damage")


async def fetch(path, timeout=None, **params):
    """The server's JSON, or an Error message for the user."""
    params = {k: v for k, v in params.items() if v is not None}
    params["format"] = "json"
    options = {"params": params, "allow_redirects": False}
    if timeout is not None:
        options["timeout"] = aiohttp.ClientTimeout(total=timeout)
    try:
        async with bot.http_session.get(path, **options) as response:
            if response.status == 200:
                return await response.json()
            if 400 <= response.status < 500:
                text = (await response.text()).strip()
                message = embeds.embed_text(text, 300) if text else ""
                message = message or \
                    f"the raid server returned HTTP {response.status}"
            else:
                message = GENERIC
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        message = GENERIC
    raise embeds.Empty(message)


async def show(interaction, build, path, table=None, card=None,
               ephemeral=False, **params):
    """Answer a command; `table` builds the sheet, `card` its card query."""
    await interaction.response.defer(thinking=True, ephemeral=ephemeral)
    try:
        data = await fetch(path, **params)
        if table and STYLE in ("image", "both"):
            drawn = table(data)
            image = await sheet_image(card(data))
            if image is not None:
                try:
                    if STYLE == "image":
                        await interaction.followup.send(
                            embed=picture(drawn), file=image)
                    else:
                        await interaction.followup.send(
                            embeds=build(data), file=image)
                    return
                except discord.HTTPException:
                    pass       # too large for Discord: send the text tables
            await interaction.followup.send(embeds=build(data))
            return
        if card and STYLE == "card":
            if table:
                # an empty selection raises Empty here: no dead link
                table(data)
            link = card_url(card(data), data)
            await interaction.followup.send(link)   # the preview is the table
            return
        await interaction.followup.send(embeds=build(data))
    except embeds.Empty as exc:
        await interaction.followup.send(f"{exc}", suppress_embeds=True)


async def sheet_image(query):
    """The whole sheet as one PNG, or None when the server is down or
    cannot draw it; the caller then sends text instead."""
    try:
        async with bot.http_session.get(
                "/card.png", params=query,
                allow_redirects=False) as response:
            if response.status != 200 \
                    or response.content_type != "image/png":
                return None
            limit = 8 * 1024 * 1024
            if response.content_length and response.content_length > limit:
                return None
            # content.read(n) returns whatever has arrived, up to n bytes,
            # not n bytes: keep reading until the end of the body
            body = bytearray()
            while chunk := await response.content.read(limit + 1 - len(body)):
                body += chunk
                if len(body) > limit:
                    return None
            return discord.File(io.BytesIO(bytes(body)), "sheet.png")
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return None


def picture(table):
    """The small embed that carries the image's title, totals and footer."""
    result = discord.Embed(title=embeds.embed_text(table.title, 256),
                            description=embeds.clean(table.intro, 4096),
                            colour=embeds.COLOUR)
    if table.gone:    # compare: who has no runs in the newer season
        result.add_field(name="No runs this season",
                         value=embeds.gone_text(table.gone), inline=False)
    result.set_footer(text=embeds.clean(table.footer, 2048))
    return result


def card_url(params, data):
    """The public card page link; `v` busts Discord's preview cache."""
    params = {k: v for k, v in params.items() if v is not None}
    if data.get("ingested_at"):
        params["v"] = data["ingested_at"]
        # a remark set by hand changes the image without a new push
        own = sorted((m["openid"], m["remark"]) for m in
                     data.get("members", []) if m.get("remark"))
        if own:
            params["v"] += "-" + hashlib.sha256(
                json.dumps(own).encode()).hexdigest()[:8]
    query = urlencode(params)
    return f"{PUBLIC}/card?{query}" if query else f"{PUBLIC}/card"


async def season_names(interaction, current):
    try:
        found = await fetch("/seasons", timeout=2)
    except Exception:
        return []
    names = [s["name"] for s in reversed(found)]
    return [app_commands.Choice(name=n, value=n) for n in names
            if current.casefold() in n.casefold()][:25]


@raid.command(description="List the stored seasons")
async def seasons(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        found = await fetch("/seasons")
    except embeds.Empty as exc:
        await interaction.followup.send(f"{exc}", suppress_embeds=True)
        return
    lines = []
    for season in reversed(found):
        line = (f"**{embeds.embed_text(season['name'])}** · "
                f"{embeds.short(season['total'])} · "
                f"{season['members']} members")
        if len("\n".join(lines + [line])) > embeds.DESC_LIMIT:
            break
        lines.append(line)
    await interaction.followup.send(embed=discord.Embed(
        title="Union Raid seasons", colour=embeds.COLOUR,
        description="\n".join(lines) or "No seasons stored yet."))


@raid.command(description="Final day of a season against the last season (default: latest)")
@app_commands.autocomplete(season=season_names)
async def season(interaction: discord.Interaction, season: str | None = None):
    await show(interaction, embeds.season, "/report", table=sheet.season,
               card=lambda data: {"season": data["season"]}, season=season)


@raid.command(description="Damage for one day (1-based)")
@app_commands.autocomplete(season=season_names)
async def day(interaction: discord.Interaction, day: int,
              season: str | None = None):
    # All days are fetched: the change column compares with the day before.
    await show(interaction, lambda data: embeds.day(data, day), "/report",
               table=lambda data: sheet.day(data, day),
               card=lambda data: {"season": data["season"], "day": day},
               season=season)


async def boss_names(interaction, current):
    """The bosses of the season the command names (default: latest)."""
    season = getattr(interaction.namespace, "season", None)
    try:
        found = await fetch("/report", timeout=2, season=season or None)
        names = sheet.boss_days(found["members"])
    except Exception:
        return []
    return [app_commands.Choice(name=n[:100], value=n[:100])
            for n in sorted(names, key=str.casefold)
            if current.casefold() in n.casefold()][:25]


def boss_card(data, name, number):
    """The card query of a boss sheet, with the boss and day it shows."""
    found = sheet.find_boss(data["members"], name, data["season"])
    if number is None:
        number = sheet.boss_days(data["members"])[found][-1]
    return {"season": data["season"], "boss": found, "day": number}


@raid.command(description="Each member's damage per hit on one boss "
              "(default: its last day in the latest season)")
@app_commands.autocomplete(boss=boss_names, season=season_names)
async def boss(interaction: discord.Interaction, boss: str,
               season: str | None = None, day: int | None = None):
    await show(interaction, lambda data: embeds.boss(data, boss, day),
               "/report", table=lambda data: sheet.boss(data, boss, day),
               card=lambda data: boss_card(data, boss, day), season=season)


NAMES_FOR = 24 * 60 * 60       # seconds before the names are fetched again
NAMES_RETRY = 10 * 60          # after a failed fetch
NAMES_LIMIT = 8 * 1024 * 1024
_names = {"names": {}, "until": 0.0}
_names_lock = asyncio.Lock()


async def public_json(session, url):
    """A JSON file from the website's public resource CDN."""
    async with session.get(url, allow_redirects=False) as response:
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        if response.content_length and response.content_length > NAMES_LIMIT:
            raise ValueError("too large")
        body = bytearray()
        while chunk := await response.content.read(
                NAMES_LIMIT + 1 - len(body)):
            body += chunk
            if len(body) > NAMES_LIMIT:
                raise ValueError("too large")
        return json.loads(bytes(body))


async def character_names():
    """{tid: name} of the game's characters, refreshed once a day; the last
    names known (none at first) when the CDN can't be read."""
    loop = asyncio.get_running_loop()
    async with _names_lock:
        if loop.time() >= _names["until"]:
            try:
                # a session of its own: the raid server's sends the read token
                async with aiohttp.ClientSession(
                        timeout=aiohttp.ClientTimeout(total=10)) as session:
                    found = characters.names(
                        await public_json(session, characters.ID_MAP),
                        await public_json(session, characters.NAME_LIST))
                if not found:
                    raise ValueError("no character names")
                _names.update(names=found, until=loop.time() + NAMES_FOR)
            except (aiohttp.ClientError, asyncio.TimeoutError,
                    ValueError, RecursionError) as exc:
                print(f"character names: {exc}", file=sys.stderr)
                _names["until"] = loop.time() + NAMES_RETRY
        return _names["names"]


@raid.command(description="One member's runs with their teams, and their "
              "results over the seasons")
@app_commands.autocomplete(season=season_names)
async def member(interaction: discord.Interaction, name: str,
                 season: str | None = None):
    await interaction.response.defer(thinking=True)
    try:
        data = await fetch("/report", member=name, season=season)
        if not data["members"]:
            raise embeds.Empty("No member matches that name.")
        try:
            past = await fetch("/history")
        except embeds.Empty:
            past = None        # the runs alone, without the history
        names = await character_names() \
            if any(m["days"] for m in data["members"][:3]) else {}
        await interaction.followup.send(
            embeds=embeds.member(data, past, names))
    except embeds.Empty as exc:
        await interaction.followup.send(f"{exc}", suppress_embeds=True)


@raid.command(description="Rank changes between two seasons (default: last two)")
@app_commands.autocomplete(old=season_names, new=season_names)
async def compare(interaction: discord.Interaction, old: str | None = None,
                  new: str | None = None):
    if bool(old) != bool(new):
        await interaction.response.send_message(
            "give both old and new, or neither", ephemeral=True,
            suppress_embeds=True)
        return
    await show(interaction, embeds.compare, "/compare", table=sheet.compare,
               card=lambda data: {"from": data["from"], "to": data["to"]},
               **{"from": old, "to": new})


@raid.command(description="Your own results over the seasons "
              "(uses your server nickname as your IGN)")
async def me(interaction: discord.Interaction):
    name = interaction.user.display_name
    # Only visible to the caller: it is personal and would clutter the channel.
    await show(interaction, lambda data: embeds.history(data, name),
               "/history", ephemeral=True)


bot.tree.add_command(raid)


@bot.tree.error
async def on_error(interaction: discord.Interaction, error: Exception):
    """Answer a command that failed outside its own error handling."""
    traceback.print_exception(type(error), error, error.__traceback__,
                              file=sys.stderr)
    message = "Something went wrong; try again later."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(
                message, ephemeral=True, suppress_embeds=True)
        else:
            await interaction.response.send_message(
                message, ephemeral=True, suppress_embeds=True)
    except discord.HTTPException:
        pass


def main():
    check_settings()
    bot.run(required("DISCORD_TOKEN"))


if __name__ == "__main__":
    main()
