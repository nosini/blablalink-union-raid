# SPDX-License-Identifier: AGPL-3.0-or-later

"""The raid sheet as a link-preview card: PNG images and the page behind them.

Discord builds a link preview by fetching the page at `/card` and reading
its Open Graph tags, so the whole sheet is drawn to one PNG image; the
page carries a component-embed payload that shows it inside one preview,
with the plain Open Graph tags as the fallback for clients that show
neither.

Drawing needs Pillow, an optional dependency (`pip install ".[card]"`).
Without it the page is still served, just without image dimensions and
without the image itself.

Nicknames are drawn with a Latin font; characters it lacks (CJK, emoji)
appear as replacement boxes.
"""

import glob
import html
import io
import json
import math
import os
import re
import threading
from urllib.parse import urlencode

from .text import plain

NAME_CHARS = 13       # an IGN is clipped to this many characters

# Discord caches a preview for ~30 minutes; a new push busts it with ?v=
CACHED = (("Cache-Control", "public, max-age=1800"),)

SCALE = 2             # two pixels per point: crisp when zoomed and scaled
PAPER = "#2B2D31"     # Discord's embed background
ZEBRA = "#303237"
INK = "#DBDEE1"
MUTED = "#949BA4"
ACCENT = "#F2A900"
COLOURS = {"green": "#57F287", "red": "#ED4245", "yellow": "#FEE75C",
           "blue": "#5865F2", "grey": MUTED, None: INK}

PAD = 14 * SCALE      # margin around everything
MAX_TEXT_WIDTH = 1600  # a long title or footer is clipped at the edge
MAX_ROWS = 200        # a union has at most 32 members
GAP = 12 * SCALE      # padding on each side of a cell
ROW_H = 19 * SCALE
TITLE_H = 24 * SCALE
INTRO_H = 20 * SCALE
HEAD_H = 22 * SCALE
FOOTER_H = 18 * SCALE

FONT_SIZES = {"title": 17 * SCALE, "intro": 13 * SCALE, "body": 13 * SCALE,
              "footer": 11 * SCALE}
BOLD = {"title": True, "intro": False, "body": False, "footer": False}

FONT_STYLES = {   # the first one found anywhere under /usr/share/fonts
    False: ("LiberationMono-Regular.ttf", "DejaVuSansMono.ttf"),
    True: ("LiberationMono-Bold.ttf", "DejaVuSansMono-Bold.ttf")}


class CardError(RuntimeError):
    """The image cannot be drawn (most likely: Pillow is missing)."""


def _font_path(bold):
    """A monospace font file, searched by name so it survives other distros."""
    override = os.environ.get("RAID_CARD_FONT")
    if override:
        if not os.path.isfile(override):
            raise CardError(f"font not found: {override}")
        return override
    for name in FONT_STYLES[bold]:
        found = glob.glob(f"/usr/share/fonts/**/{name}", recursive=True)
        if found:
            return found[0]
    return None


class _Fonts:
    """The fonts used by the card, or Pillow's default when none is found."""

    def __init__(self):
        try:
            from PIL import ImageFont
        except ImportError as exc:
            raise CardError("Pillow is not installed") from exc
        self._fonts = {}
        for bold, sizes in ((False, FONT_SIZES), (True, FONT_SIZES)):
            for name, size in sizes.items():
                self._fonts[bold, name] = self._load(ImageFont, bold, size)

    def _load(self, ImageFont, bold, size):
        path = _font_path(bold)
        if path:
            try:
                return ImageFont.truetype(path, size)
            except OSError as exc:    # the file exists but is no font
                raise CardError(f"cannot load the font {path}") from exc
        try:                       # Pillow's built-in font, sized since 10.1
            return ImageFont.load_default(size=size)
        except TypeError as exc:
            raise CardError("Pillow 10.1 or newer is needed for the "
                            "built-in font") from exc

    def font(self, name):
        return self._fonts[BOLD[name], name]

    def length(self, text, name="body"):
        return self.font(name).getlength(text)

    def clip(self, text):
        """An IGN that fits: too long becomes '…'."""
        text = plain(str(text))[:NAME_CHARS * 4]
        limit = self.length("M" * NAME_CHARS)
        if self.length(text) <= limit:
            return text
        low, high = 0, len(text)
        while low < high:
            mid = (low + high + 1) // 2
            if self.length(text[:mid] + "…") <= limit:
                low = mid
            else:
                high = mid - 1
        return text[:low] + "…"


_FONTS = None
_LOCK = threading.RLock()   # FreeType faces are not safe to share across threads


def fonts():
    global _FONTS
    with _LOCK:
        if _FONTS is None:
            _FONTS = _Fonts()
        return _FONTS


def _layout(table):
    """(width, height, column widths, drawn cell texts) of the image."""
    with _LOCK:
        try:
            pen = fonts()
            if len(table.rows) > MAX_ROWS:   # before measuring any of them
                raise CardError("too many rows for one card")
            ign = table.header.index("IGN") if "IGN" in table.header else None
            cells = [[pen.clip(str(c)) if i == ign else plain(str(c))
                      for i, c in enumerate(values)]
                     for values, _ in table.rows]
            columns = [int(max(pen.length(text)
                               for text in [plain(str(table.header[i]))] +
                               [row[i] for row in cells])) + 2 * GAP
                       for i in range(len(table.header))]
            lines = ((plain(str(table.title)), "title"),
                     (plain(str(table.intro).replace("**", "")), "intro"),
                     (plain(str(table.footer)), "footer"))
            text_width = min(max(math.ceil(pen.length(text, name))
                                 for text, name in lines), MAX_TEXT_WIDTH)
            width = max(2 * PAD + sum(columns), 2 * PAD + text_width)
            height = (PAD + TITLE_H + INTRO_H + HEAD_H + len(cells) * ROW_H
                      + FOOTER_H + PAD)
            return width, height, columns, cells
        except (OSError, ValueError, MemoryError) as exc:
            raise CardError("cannot lay out the card") from exc


def png(table):
    """The sheet as one PNG image, every row included."""
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise CardError("Pillow is not installed") from exc
    with _LOCK:
        try:
            width, height, columns, cells = _layout(table)
            pen = fonts()
            image = Image.new("RGB", (width, height), PAPER)
            draw = ImageDraw.Draw(image)

            def text(xy, value, name, colour):
                draw.text(xy, plain(str(value)), font=pen.font(name),
                          fill=colour)

            y = PAD
            text((PAD, y), table.title, "title", ACCENT)
            y += TITLE_H
            text((PAD, y), table.intro.replace("**", ""), "intro", MUTED)
            y += INTRO_H
            for i, head in enumerate(table.header):
                x = PAD + sum(columns[:i]) + (
                    GAP if i in table.left else
                    int(columns[i] - GAP - pen.length(plain(str(head)))))
                text((x, y), head, "body", ACCENT)
            y += HEAD_H
            for number, ((_, colours), row) in enumerate(zip(table.rows,
                                                             cells)):
                if number % 2:  # a faint zebra line to follow the rows
                    draw.rectangle((0, y, width, y + ROW_H), fill=ZEBRA)
                for i, value in enumerate(row):
                    x = PAD + sum(columns[:i]) + (
                        GAP if i in table.left else
                        int(columns[i] - GAP - pen.length(value)))
                    text((x, y), value, "body", COLOURS[colours[i]])
                y += ROW_H
            text((PAD, height - FOOTER_H), table.footer, "footer", MUTED)
            out = io.BytesIO()
            image.save(out, "PNG")
            return out.getvalue()
        except (OSError, ValueError, MemoryError) as exc:
            raise CardError("cannot draw the card") from exc


def _markdown(text):
    """One line in a component: no controls, no live Discord markup."""
    text = plain(str(text))
    return re.sub(r"([\\*_~`|\[\]()<>#])", r"\\\1", text)


def _payload(parts):
    payload = json.dumps({"component": {
        "type": 17, "accent_color": int(ACCENT[1:], 16),
        "components": parts}}, separators=(",", ":"))
    return payload.replace("<", "\\u003c")


def _component(table, url, has_image=True):
    """The component-embed payload: the image as one preview."""
    parts = [{"type": 10, "content":
              f"## **{plain(str(table.title))}**\n{plain(str(table.intro))}"}]
    if table.gone:
        gone = ", ".join(_markdown(name) for name in table.gone[:12])
        parts.append({"type": 10,
                      "content": f"-# No runs this season: {gone}"})
    if has_image:
        parts.append({"type": 12, "items": [
            {"media": {"url": url}, "description": "the table"}]})
    parts.append({"type": 10, "content": f"-# {plain(str(table.footer))}"})
    payload = _payload(parts)
    if len(payload.encode("utf-8")) > 2950 and table.gone:
        del parts[1]       # the image matters more than who is missing
        payload = _payload(parts)
    return payload


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<meta property="og:site_name" content="Union Raid">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{intro}">
{image_tag}
{dims}
<meta property="og:url" content="{url}">
<meta property="og:type" content="article">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="{accent}">
<script id="discord:component-embed" type="application/json">{payload}</script>
<style>
body{{background:#1e1f22;color:#dbdee1;font:15px/1.5 system-ui,sans-serif;
margin:0;padding:2rem 1rem}}
main{{max-width:52rem;margin:0 auto}}
img{{display:block;width:100%;border-radius:.5rem;margin:1rem 0}}
.intro{{color:#949ba4}}
footer{{color:#949ba4;font-size:.85rem;margin-top:1rem}}
</style>
</head>
<body>
<main>
<h1>{title}</h1>
<p class="intro">{intro}</p>
{img}
{gone}
<footer>{footer}</footer>
</main>
</body>
</html>
"""


def page(table, base, params):
    """The page Discord reads: Open Graph tags, the component payload and
    the image, so the link opens the same sheet for people."""
    query = urlencode(params)
    src = f"/card.png?{query}" if query else "/card.png"
    url = base + src
    title = html.escape(plain(str(table.title)))
    intro = html.escape(plain(str(table.intro).replace("**", "")))
    try:
        width, height, _, _ = _layout(table)
        dims = (f'<meta property="og:image:width" content="{width}">'
                f'<meta property="og:image:height" content="{height}">')
        has_image = True
    except CardError:
        dims = ""    # optional: Discord measures the image without them
        has_image = False
    # `base` may be the request's Host header: every URL is escaped so it
    # cannot break out of the attribute or element it is written into.
    # (The payload keeps them raw: JSON escapes are its own protection.)
    image_tag = f'<meta property="og:image" content="{html.escape(url)}">' \
        if has_image else ""
    image = f'<img src="{html.escape(src)}" alt="the table">' \
        if has_image else ""
    gone = ('<p class="intro">No runs this season: '
            + html.escape(", ".join(plain(str(name))
                                    for name in table.gone)) + "</p>") \
        if table.gone else ""
    # _component escapes < so a nickname cannot close the script tag.
    payload = _component(table, url, has_image)
    page_url = f"{base}/card?{query}" if query else f"{base}/card"
    return PAGE.format(
        title=title, intro=intro, image_tag=image_tag, dims=dims,
        url=html.escape(page_url), accent=ACCENT,
        payload=payload, img=image, gone=gone,
        footer=html.escape(plain(str(table.footer))))
