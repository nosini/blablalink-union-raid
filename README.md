# blablalink-union-raid

Per-member Union Raid damage from [blablalink.com](https://www.blablalink.com/):
each member's damage in every run (up to three per day), the daily total and
the season total.

No dependencies beyond Python 3.11. Two optional extras: the server's
link-preview cards (below) draw their images with Pillow
(`pip install ".[card]"`), and reading the login from a browser needs
gallery-dl (`pip install ".[browser]"`).

## Usage

Run `python -m blablalink_union_raid` from this folder, or
`pip install .` for the `blablalink-union-raid` command.

### Without giving the tool your login

1. Open the Union Raid page in Shifty's Pad while logged in.
2. In the browser's developer tools, Network tab, find the request
   `GetUnionRaidData` (current season) or `GetUnionRaidDataOfGuildSeason`
   (a past season). Save its **response** as `raid.json` ("Copy response").
3. Report on it:

```sh
python -m blablalink_union_raid report raid.json
python -m blablalink_union_raid report raid.json --day 2
python -m blablalink_union_raid report raid.json --format summary-csv > raid.csv
python -m blablalink_union_raid report raid.json --member alice --format json
```

Formats: `table` (default, one table per day plus season totals),
`summary-csv` (a row per member and day, runs side by side, with day and
member totals), `runs-csv` (a row per run), `json`.

### Fetching directly

Export your blablalink.com cookies from the browser as a Netscape
`cookies.txt`. They are your login: keep the file private (this repo's
`.gitignore` excludes `cookies*.txt`). They are only sent to
`api.blablalink.com`.

Or let the tool read the login from your browser, as gallery-dl does
(`pip install gallery-dl`, or `pip install ".[browser]"`):
replace `--cookies cookies.txt` with `--cookies-from-browser brave`
(`NAME[+KEYRING][:PROFILE]`, e.g. `brave:Profile 1`, `firefox`). It only
reads the `.blablalink.com` cookies, and it picks up the browser's renewed
login every run, so nothing expires on you. Run it on the PC where the
browser is, while logged in there. gallery-dl is GPL-2.0-only and is not
bundled, only imported when you use this option.

By default the tool finds your union's `guild_id` and area itself (the
website's `GetMyGuildInfo` request), so `--guild-id`, `--area-id` and
`--openid` can be left out. Give them only for another union, or if the
tool says it can't find them; they appear in the payload of the requests
above (Network tab):

```sh
# the newest season
python -m blablalink_union_raid fetch --cookies cookies.txt \
  --guild-id GUILD --area-id AREA --openid 29080-123… -o raid.json
# another season (1000046 is S46)
python -m blablalink_union_raid fetch --cookies cookies.txt \
  --guild-id GUILD --area-id AREA --season-id SEASON -o raid.json
python -m blablalink_union_raid report raid.json
```

`raid.json` holds every member's names and openids; treat it as private too.

## History and season comparison

Keep each season's result, then see who moved up or down in the damage
ranking:

```sh
# after saving each season's response as raid.json (see above)
python -m blablalink_union_raid ingest raid.json --season 2026-10
python -m blablalink_union_raid seasons
python -m blablalink_union_raid compare                  # last two by name
python -m blablalink_union_raid compare --from 2026-09 --to 2026-10
python -m blablalink_union_raid compare --format csv     # or json
```

```
2026-09 -> 2026-10
Member  Rank  Was  Move          Lv          Total            Was          Change
Bob        1    3  up 2    522 (+2)  5,500,000,000  2,600,000,000  +2,900,000,000
Dave       2    -  new          480  2,500,000,000              -
Alice      3    1  down 2  530 (+2)  1,000,000,000  3,900,000,000  -2,900,000,000
Carol      -    2  absent         -              -  3,000,000,000
```

- `report` reads a stored season too, without the JSON file:
  `report --season 2026-10`, or just `report` for the latest one. All its
  options (`--day`, `--member`, `--format`) work the same.
- A stored season's report also compares with the season before it: the
  season totals show each member's rank, their rank before, how far they
  moved and the damage change, and members with no runs are listed below.
  `summary-csv` and `json` get the same data. Use `--against SEASON` to pick
  another season (also for a report from a file, which otherwise has no
  comparison) or `--no-compare` to turn it off. A single `--day` has no
  comparison, since it belongs to the season totals. `--member` only filters
  what is shown; ranks are always those of the whole union.
- Rank is by total damage in the season, highest first; equal damage shares
  a rank (1, 2, 2, 4). Members are matched by openid, so a renamed member keeps their history and shows the new name.
- `Lv` is the member's level now, with the change since the older season in
  brackets when both seasons have it (see Data).
- `new`: wasn't in the older season. `absent`: has no runs in the newer one.
  The data only lists members who fought, so absent can also mean a member who
  skipped the raid, not only one who left the union.
- Seasons are ordered by name, with numbers compared as numbers (`2026-09`
  before `2026-10`, `S9` before `S10`), whatever order you ingest them in. The
  default comparison is the last two by name; the heading of the output shows
  which.
  Use names that sort chronologically, or pick the pair with `--from` and
  `--to`. Ingesting a name again replaces it, so a running season can be
  updated as it goes.
- The history is a SQLite file at
  `~/.local/share/blablalink-union-raid/history.sqlite3` (or under
  `$XDG_DATA_HOME`; override with `--db`), readable only by its owner (an
  older, more open file is tightened when opened). It holds
  member names and openids and is deliberately outside this repository.
  Delete the file to forget everything.

## Data

The API returns one row per run (`participate_data`: `openid`, `nickname`,
`day`, `boss_id`, `step`, `difficulty`, `level`, `total_damage`,
`is_final_hit`, `element_id` (a list), `icon_id` (the boss's icon name),
`monster_model_id`, `name_localvalues` and `squad`). The history keeps all of
them, with the boss name in the language chosen at ingest. `level` is the raid
tier of the run. The `squad` lists the characters used (`slot`, `tid`,
`costume_id`, `lv`, `combat`).

A member's **level** is the highest `lv` in their squads. The characters of a
squad share one level (the sync level), so that is the member's level. It is
shown as `Lv` in the season totals, as `level` in `summary-csv` and `json`,
and stays empty for seasons ingested without squad data. The `json` output
also includes the squad, boss elements and boss icon; `runs-csv` adds the
boss model.

Databases made by an earlier version are updated when opened. Runs ingested
before that have no squad data until you ingest their file again. Runs are grouped per member in API order and
numbered per day, days start at 1. A member's total is the sum of their runs.

## Tests

```sh
python -m unittest discover -s tests -t .
```

The card image tests need Pillow and are skipped without it, like the bot's
tests without discord.py.

## License

GNU Affero General Public License, version 3 or later (see [LICENSE](LICENSE)).

## Server and Discord bot

Run the scraper on your own PC (the cookies never leave it), push each
fetch to a small server, and let a Discord bot read from it.

```
PC: push --PUT, write token--> Traefik --> api (SQLite) <--GET, read token-- bot --> Discord
```

- `blablalink_union_raid/server.py` is the API (`Dockerfile.server`). Two
  different bearer tokens: `RAID_WRITE_TOKEN` (push only) and
  `RAID_READ_TOKEN` (reading only).
- `bot/bot.py` is the Discord bot (`Dockerfile.bot`). It connects out to
  Discord, so it needs no port. Slash commands: `/raid seasons`,
  `/raid season`, `/raid day`, `/raid boss`, `/raid member`,
  `/raid compare`, `/raid me`.
- `deploy/compose.yaml` runs both behind Traefik (`raid.${DOMAIN}.${TLD}`).
  Supply `DOMAIN`, `TLD`, `RAID_WRITE_TOKEN`, `RAID_READ_TOKEN` and
  `DISCORD_TOKEN` as environment inputs; generate the tokens with
  `openssl rand -base64 32`. Optionally `RAID_STYLE`, `RAID_PUBLIC_URL`,
  `RAID_PUBLIC_CARD` and `RAID_REMARKS` (see below).

Create the bot at <https://discord.com/developers/applications> (Bot tab
gives `DISCORD_TOKEN`; no privileged intents needed). Invite it with an
OAuth2 URL with the `applications.commands` scope (add `bot` to see it in
the member list).

Name seasons by their number, not by month: they run about every three
weeks, so two can fall in one month. The season id is 1000000 plus the
number (`1000046` is S46), and `push --season-id 1000046` names it `S46` by
itself; `--season S46` picks the same season. Without either, `push` takes
the newest season. While a season runs, and until a day after its results
are calculated, the website reads it with a different request than a
finished one; `push` and `fetch` look this up in the website's season list
and do the same. `remove --season NAME`
deletes a season from the server; pushing a name again replaces it, unless
the new data has no runs (`push` then says so and sends nothing, and the
server refuses it too) or less than half the stored runs (`push --force`
overrides that).

While a season runs, `push` and `fetch` also read the union's member list,
as the website's union page does, so the sheets can list who has not hit
yet. Each day's sheet lists the members without runs that day below the
ranked members, with `-` as their rank, `0/3` attempts and "No runs", and
the intro counts them. `/raid me` shows "No runs" for those seasons too. A
listed member is matched to their runs by id, or by nickname when the id
does not match. Each push replaces the stored list; a push without one (a
finished season read with the past-season request) keeps it. When the list
can't be read, `push` warns and sends the runs without it. Members who
played on another day of the season are listed on a day they missed even
without the member list.

### A member's view

`/raid member NAME` shows each member whose nickname contains NAME (up
to three) in one season, the latest by default: their rank, attempts,
damage and change, and every run in bold with the boss, the damage and
"Fin" when it finished off the boss, and the team on the lines below it,
its characters in slot order. Below that comes
what `/raid me` shows: the member's result on the final day of every
stored season, with the number of seasons, their best rank and their
average rank. The seasons are matched by openid, so a renamed member
keeps their history; a season without that openid is matched by
nickname, if only one member has it. When everything does not fit in
one Discord message, older seasons are left out first, then runs.

The character names come from two public files of the website, which
the bot reads once a day (the read token is never sent there). If they
can't be read, the team shows the characters' ids (`#301001`).

### Damage per boss

`/raid boss` shows how much damage each member does to one boss: their
hits on it, the average damage per hit, their best hit and their total,
ranked by the average. The boss is picked from the season's bosses (the
name, or a part only one boss's name contains); `season` defaults to the
latest one. Normal and hard mode do very different damage, so the sheet
covers one day: the last day the boss was fought, or the one given with
`day`. The footer names the other days it was fought on.

A hit that finished off the boss stops when the boss's health runs out, so
the average leaves it out; such hits show their count in blue. A member
whose only hits on the boss were finishing hits gets the average of those,
in grey. Best and Total count every hit.

### Remarks

Remarks are off by default. With `RAID_REMARKS=1` set on the server (the
`api` service), the Remark column of `/raid season`, `/raid day 2` and
`/raid me` gives each member one or more remarks on day 2 (hard mode, the
last day of a season), in the text tables and the card images alike:

- **Blundered**: one run did less than half of the member's best run
  that day, as happens when a run is quit by mistake. A run that finished
  off a boss is not counted, since it can be short for a good reason.
- **Did not finish attempt**: fewer than 3 runs on day 2.
- **Naisu Gemmu**: neither of the above.

"Finisher" follows when the member finished off a boss. The remarks come
from the stored runs alone; no data is sent anywhere to make them. While
day 2 is still running, members who have not used all their runs yet show
"Did not finish attempt".

The union leader can also give a member a remark by hand for one season.
It takes the place of the worked-out remark on that season's day 2, shows
whether or not `RAID_REMARKS` is set, and stays when the season is pushed
again. `remark` sends it with the write token, like `push`:

```
blablalink-union-raid remark --url https://raid.example.org --season S47 Alice "Disconnected, excused"
blablalink-union-raid remark --url https://raid.example.org --season S47 --clear Alice
```

The member is a nickname, ignoring case, or a part of one that only one
member's nickname contains, or an openid. When several members match, the
server lists them with their openids; give the openid then. A remark is one
line of at most 64 characters (quote it when it has spaces; put `--` before
a remark that starts with `-`). `--clear` goes back to the worked-out
remark. Removing the season removes its remarks too.

A member who has no runs in the season (for example, someone who did not
take part at all) needs `--no-runs` and their nickname in full:

```
blablalink-union-raid remark --url https://raid.example.org --season S47 --no-runs Carol "On holiday"
```

A member on the union's member list (see above) is found like a member
with runs and needs no `--no-runs`. Without `--no-runs`, a name that
matches no member is refused, so a typo does not add a member. On day 2,
the remark of a member without runs that day shows in place of "No runs",
and `/raid me` shows it too. If that nickname appears on the member list
or with runs later, the remark goes to that member. `--clear Carol`
removes the remark again, without `--no-runs`.

### Card images and link previews (optional)

The coloured text tables wrap badly on a phone. `RAID_STYLE` picks what
the bot sends:

- `ansi` (the default): the coloured text tables, as before.
- `image`: the whole sheet as one PNG image attached to the message, the
  way the text tables are. It scales to the phone's width, and tapping it
  shows it full size.
- `both`: the coloured text tables and the image.
- `card`: a link to the server's card page, whose preview shows the
  image too. This one needs more: `RAID_PUBLIC_URL`, the server's public
  address (`https://raid.example.org`), goes to the bot — for the links it
  posts — and to the api service as well, because without it the page
  takes its address from the request's `Host` header, which a client can
  forge. The server also needs `RAID_PUBLIC_CARD=1`, because Discord's
  crawler cannot send the read token — anyone with the link can then read
  the raid data, member names included. The bot adds a version stamp to
  its links, so a new push shows fresh data despite Discord's
  ~30-minute preview cache.

Only `/raid day`, `/raid season`, `/raid boss` and `/raid compare` send
cards; the member views stay coloured text, which wraps fine for one
member. Image
and page come from the server's card routes, which answer the read token
(and anyone with `RAID_PUBLIC_CARD=1`):

- `GET /card?season=&day=` (or `?from=&to=`): the page whose Open Graph
  tags describe the sheet; a component-embed payload in it shows the
  image in one preview.
- `GET /card.png?season=&day=`: the whole sheet as one image.
- `?season=&boss=&day=` on either route: the damage per boss sheet.

Drawing the image needs Pillow and a font; `Dockerfile.server` installs
both, and `pip install ".[card]"` brings the Pillow part elsewhere.
Without Pillow the `image` and `both` styles fall back to the coloured text
tables; `card` still posts the link, whose page then has no image.
`RAID_CARD_FONT` can point at another monospace TrueType font, for
nicknames the bundled one cannot draw (it has Latin scripts only). If that
file is missing, the card routes report that the image can't be drawn
rather than falling back to the bundled font.

### Write token from OpenBao (optional)

Instead of `RAID_WRITE_TOKEN`, `push`, `remove` and `remark` can read the
token from OpenBao: set `BLABLALINK_UNION_RAID=openbao` (underscores: a shell can't
export a hyphenated name, though `env 'BLABLALINK-UNION-RAID=openbao' …` is
accepted too). It then wins over `RAID_WRITE_TOKEN`. Without the variable
nothing changes.

The token is the key `RAID_WRITE_TOKEN` of a KV secret on the `kv` mount;
its path comes from `BLABLALINK_UNION_RAID_OPENBAO_PATH` (for example
`apps/union-raid/production`) and has no default. The login is the homelab deployments' one:
Pocket ID through the OIDC role `deploy` (read-only `deploy-read` policy),
cached for up to eight hours, done by that repository's
`scripts/openbao-session`. That code is not copied here. Either run under it:

```sh
export BLABLALINK_UNION_RAID_OPENBAO_PATH=apps/union-raid/production
BLABLALINK_UNION_RAID=openbao /path/to/openbao-session -- \
  blablalink-union-raid push --url https://raid.example.org --cookies-from-browser brave --season-id 1000046
```

or set `BLABLALINK_UNION_RAID_OPENBAO_SESSION` to the helper's path, and the
tool starts itself under it when there is no session:

```sh
export BLABLALINK_UNION_RAID=openbao
export BLABLALINK_UNION_RAID_OPENBAO_PATH=apps/union-raid/production
export BLABLALINK_UNION_RAID_OPENBAO_SESSION=/path/to/openbao-session
blablalink-union-raid push --url https://raid.example.org --cookies-from-browser brave --season-id 1000046
```

The first run opens the browser for the login; later runs reuse it. It only
reads `BAO_ADDR` (https only, no redirects or proxies) and `BAO_TOKEN`, which
the helper sets, and honours `BAO_CACERT`. Errors never print what OpenBao
answered. Store the token once with, for example,
`bao kv put -mount=kv apps/union-raid/production RAID_WRITE_TOKEN=…`
(adding keys to an existing secret needs `kv patch`, or `put` with all keys).

On the PC, run this from a timer or cron (it re-sends the newest season,
replacing the stored copy, and moves on to the next season by itself):

```sh
RAID_WRITE_TOKEN=… python -m blablalink_union_raid push \
  --url https://raid.example.org --cookies cookies.txt \
  --guild-id GUILD --area-id AREA --openid 29080-123…
```
