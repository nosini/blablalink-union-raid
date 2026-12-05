# SPDX-License-Identifier: AGPL-3.0-or-later

"""Character names for the squads of Union Raid runs.

A run's squad lists its characters by `tid`. The website's raid page turns
a tid into a character the way this module does: `character_id_map.json`
maps the tid (`id`) to the character's `resource_id`, and the character
list (`nikke_list_en_v2.json`) has the name of each `resource_id`. Both
are public files on the website's resource CDN, under paths the site
hashes with `resource_url`.
"""

import hashlib

from .text import plain

CDN = "https://sg-tools-cdn.blablalink.com"
# Seeds of the site's getDjb2Mod for each directory level of a path.
PRIMES = (224737, 1000639, 2654435761, 2654435769, 1000621, 4294967291)
NAME_CHARS = 40
MAX_ENTRIES = 20000      # the files have about 2,000 and 200 entries


def _int32(number):
    number &= 0xFFFFFFFF
    return number - 2**32 if number >= 2**31 else number


def _djb2(text, seed):
    """The site's djb2: each step is cut to a signed 32-bit int, as JS's
    `&` does."""
    value = seed
    for char in text:
        value = _int32(value * 33 + ord(char))
    return value


def _directory(path, prime):
    value = _djb2(path, prime) % prime      # never negative in Python
    letters = chr(97 + value // 26 % 26) + chr(97 + value % 26)
    return f"{letters}-{value % 99:02d}"


def resource_url(path):
    """The CDN address of one of the site's in-game resources, as its
    getIngameResourceUrl makes it (not for spine animations): every
    directory becomes two letters and two digits from a hash of the whole
    path, and the file name the path's md5."""
    path = path.lstrip("/")
    parts = [part for part in path.split("/") if part]
    out = [_directory(path, PRIMES[i]) for i in range(len(parts) - 1)]
    extension = ".".join(parts[-1].split(".")[1:])
    out.append(hashlib.md5(path.encode()).hexdigest() + "." + extension)
    return f"{CDN}/" + "/".join(out)


ID_MAP = resource_url("/character/character_id_map.json")
NAME_LIST = resource_url("/character/en/nikke_list_en_v2.json")


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def names(id_map, name_list):
    """{tid: name} from the two files; entries that don't fit are skipped."""
    by_resource = {}
    for entry in (name_list if isinstance(name_list, list) else [])[
            :MAX_ENTRIES]:
        if not isinstance(entry, dict):
            continue
        resource = _number(entry.get("resource_id"))
        local = entry.get("name_localkey")
        name = local.get("name") if isinstance(local, dict) else None
        name = " ".join(plain(name).split())[:NAME_CHARS].strip() \
            if isinstance(name, str) else ""
        if resource is not None and name:
            by_resource.setdefault(resource, name)
    found = {}
    for entry in (id_map if isinstance(id_map, list) else [])[:MAX_ENTRIES]:
        if not isinstance(entry, dict):
            continue
        tid = _number(entry.get("id"))
        name = by_resource.get(_number(entry.get("resource_id")))
        if tid is not None and name:
            found[tid] = name
    return found


def team(squad, known):
    """The squad's character names in slot order; '#tid' for unknown ones."""
    members = [c for c in squad if isinstance(c, dict)]
    members.sort(key=lambda c: (_number(c.get("slot")) is None,
                                _number(c.get("slot")) or 0))
    out = []
    for character in members:
        tid = _number(character.get("tid"))
        if tid is None:
            continue
        out.append(known.get(tid) or f"#{tid}")
    return out
