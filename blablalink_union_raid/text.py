# SPDX-License-Identifier: AGPL-3.0-or-later

"""Text that other players control: nicknames, boss and season names.

Every renderer (terminal tables, CSV files, Discord messages, card images)
passes such text through `plain` first, so a nickname can't carry terminal
escapes, line breaks that forge table rows, right-to-left overrides, lone
surrogates that fail to encode, or thousands of stacked accents.
"""

import re
import unicodedata

# Line and tab characters become one space rather than vanishing, so
# "A\nB" stays two words.
_BREAKS = re.compile("[\t\n\v\f\r\x1c-\x1f\x85\u2028\u2029]+")
# Control (C0, DEL, C1), format (BiDi overrides, zero-width) and surrogate.
_DROP = {"Cc", "Cf", "Cs"}
# Combining marks kept after one base character: enough for real scripts,
# not for "zalgo" text that paints over the rows above and below.
MARKS = 2


def plain(text):
    """`text` as one line of printable characters."""
    text = unicodedata.normalize("NFC", _BREAKS.sub(" ", str(text)))
    out, marks = [], 0
    for ch in text:
        category = unicodedata.category(ch)
        if category in _DROP:
            continue
        if category in ("Mn", "Me"):
            marks += 1
            if marks > MARKS:
                continue
        else:
            marks = 0
        out.append(ch)
    return "".join(out)


def csv_cell(text):
    """A text cell that a spreadsheet won't run as a formula.

    Excel, LibreOffice and Google Sheets treat a cell starting with = + - @
    (also after spaces, a tab or a carriage return) as a formula; a leading
    apostrophe makes it text. Only for text columns: numbers stay numbers.
    """
    text = plain(text)
    if text.lstrip(" \t\r").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text
