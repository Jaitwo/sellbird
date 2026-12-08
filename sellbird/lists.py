"""List-only mode: a call-and-visit list from OpenStreetMap, as one CSV.

For an operator who wants the list and nothing else: the businesses of a few
segments in a few areas, each with the phone number, public email address and
website OpenStreetMap carries, and a contact status the operator keeps by
hand.

Nothing here touches the database. No company, person or draft is stored, so
a running Sellbird has nothing from this list to write to or send to. The CSV
is the record: run it again and the status and notes typed into it are kept,
new businesses are added, and anything on the do-not-contact list is marked.

One Overpass request per area, one area at a time (see the etiquette notes on
``OpenStreetMap`` in collectors/discover.py, whose mirrors and timeouts this
reuses). OpenStreetMap maps premises volunteers happened to add, so the list
is a start, never the whole market.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import unicodedata
from collections import Counter
from pathlib import Path

import httpx

from sellbird.collectors.discover import OpenStreetMap, normalize_domain
from sellbird.config import ConfigError, language_of
from sellbird.gate import do_not_contact_match

logger = logging.getLogger("sellbird.lists")

# Column keys, in order. The header a file gets depends on the language.
FIELDS = ("segment", "area", "name", "address", "town", "phone", "email",
          "website", "status", "notes", "source")
HEADERS = {
    "en": dict(zip(FIELDS, ("segment", "area", "name", "address", "town", "phone",
                            "public_email", "website", "contact_status", "notes",
                            "source"))),
    "es": dict(zip(FIELDS, ("segmento", "provincia", "nombre", "direccion", "localidad",
                            "telefono", "correo_publico", "web", "estado_contacto",
                            "notas", "fuente"))),
}
NOT_CONTACTED = {"en": "Not contacted", "es": "Sin contactar"}
DO_NOT_CONTACT = {"en": "Do not contact", "es": "No contactar"}
_ALL_DNC = {v.lower() for v in DO_NOT_CONTACT.values()}

_PHONE_KEYS = ("phone", "contact:phone", "contact:mobile", "mobile")
_EMAIL_KEYS = ("email", "contact:email")
_SITE_KEYS = ("website", "contact:website", "url")
_EMAIL_RE = re.compile(r"^[^@\s;,]+@[^@\s;,]+\.[^@\s;,]+$")
# A phone number may start with "+": that is not a spreadsheet formula.
# How many times the mirrors are walked for one area before it is given up
# on for this run. Public instances fail one request and answer the next.
ROUNDS = 3

_PLAIN_PHONE_RE = re.compile(r"^\+?[\d\s()./-]+(?: / \+?[\d\s()./-]+)*$")


# Where a row came from is read off its source link: each source searches,
# and may retire, only its own rows.
OSM_SOURCE = "https://www.openstreetmap.org/"
# Cells a later run fills when it knows more, and never empties.
_FILLABLE = ("address", "town", "phone", "email", "website")
# Hosts many unrelated businesses share: the same one proves nothing.
_SHARED_HOSTS = frozenset((
    "facebook.com", "instagram.com", "linktr.ee", "wa.me", "google.com",
    "business.site", "wixsite.com", "blogspot.com", "linkedin.com", "x.com",
    "twitter.com", "tiktok.com", "youtube.com", "habitissimo.es"))
_LEGAL_FORM_RE = re.compile(r"\b(s l u|s l|s a|s c|c b|slu|sl|ltd|llc|inc|gmbh)$")


class ListsError(ConfigError):
    """The list can't be built as asked; the message says what to change."""


def _header(language: str) -> dict:
    return HEADERS.get(language, HEADERS["en"])


def build_query(code: str, tags: list[str], timeout: int) -> str:
    """Every business carrying one of ``tags`` inside the area ``code``."""
    clauses = "".join(
        f'nwr["{key}"="{value}"](area.a);'
        for key, value in (tag.split("=", 1) for tag in tags))
    return (f'[out:json][timeout:{timeout}];area["ISO3166-2"="{code}"]->.a;'
            f'({clauses});out tags center;')


async def _overpass(client: httpx.AsyncClient, body: str, endpoints=(),
                    refused: dict | None = None) -> dict:
    """POST one query, walking the mirrors. Raises rather than return an
    empty answer: a mirror that throttles or refuses must never read as
    "nobody here".

    A mirror can also refuse with HTTP 200: overpass-api.de answers a client
    it has blocked with ``{"error": "..."}`` and no ``elements``. That is a
    refusal by that one service, so the next mirror is asked, and when every
    mirror has refused the run stops with what they said. A mirror that
    refused in so many words goes into ``refused`` and is not asked again in
    this run: a block is not a hiccup to retry through."""
    osm = OpenStreetMap
    headers = {"User-Agent": "Sellbird/0.1 (open-source sales agent; "
                             "github.com/ethanplusai/sellbird)"}
    refused = {} if refused is None else refused
    said: list[str] = [f"{e.split('/')[2]}: {why}" for e, why in refused.items()]
    asked = 0
    for endpoint in endpoints or osm.ENDPOINTS:
        if endpoint in refused:
            continue
        if asked:
            await asyncio.sleep(osm.BACKOFF)
        asked += 1
        host = endpoint.split("/")[2]
        try:
            r = await client.post(endpoint, content=body.encode(), headers=headers,
                                  timeout=osm.HTTP_TIMEOUT)
        except httpx.HTTPError as e:
            logger.warning("lists: %s unreachable (%s)", host, e)
            said.append(f"{host}: unreachable")
            continue
        if r.status_code in osm.RETRY_STATUSES:
            logger.warning("lists: %s is throttling or down (%s)", host, r.status_code)
            said.append(f"{host}: HTTP {r.status_code}")
            continue
        r.raise_for_status()
        try:
            data = r.json()
        except ValueError:
            said.append(f"{host}: an answer that is not JSON")
            continue
        if not isinstance(data, dict) or "elements" not in data:
            reason = str(data.get("error") if isinstance(data, dict) else "")[:200]
            logger.warning("lists: %s refused the search (%s)", host, reason or "no reason given")
            said.append(f"{host}: {reason or 'no results and no reason'}")
            if reason:
                refused[endpoint] = reason
            continue
        # Overpass also answers 200 with a "remark" when the query ran out of
        # time or memory: what it returned is partial, which is worse than
        # an error.
        remark = str(data.get("remark") or "")
        if "error" in remark.lower():
            raise ListsError(f"Overpass could not finish the search: {remark[:200]}")
        return data
    raise ListsError(
        "No public Overpass mirror answered the search (" + "; ".join(said) + "). "
        "It is free volunteer infrastructure: wait a few minutes and run it again.")


def _first(tags: dict, keys) -> str:
    for key in keys:
        value = str(tags.get(key) or "").strip()
        if value:
            return value
    return ""


def _phones(tags: dict) -> str:
    """Every number the business publishes, once each, " / " between them."""
    seen: list[str] = []
    for key in _PHONE_KEYS:
        for number in re.split(r"[;,]", str(tags.get(key) or "")):
            number = re.sub(r"\s+", " ", number).strip()
            digits = re.sub(r"\D", "", number)
            if len(digits) >= 7 and digits not in {re.sub(r"\D", "", s) for s in seen}:
                seen.append(number)
    return " / ".join(seen)


def _email(tags: dict) -> str:
    """The address the business itself put on the map, if it looks like one."""
    for key in _EMAIL_KEYS:
        for address in re.split(r"[;,\s]+", str(tags.get(key) or "")):
            address = address.strip().lower()
            if _EMAIL_RE.match(address):
                return address
    return ""


def _segment_of(tags: dict, segments: dict[str, list[str]]) -> str:
    for name, wanted in segments.items():
        for tag in wanted:
            key, value = tag.split("=", 1)
            if value in [v.strip() for v in str(tags.get(key) or "").split(";")]:
                return name
    return ""


def rows_from_elements(elements: list[dict], area: str,
                       segments: dict[str, list[str]]) -> tuple[list[dict], int]:
    """(rows, unnamed): one row per named business; unnamed ones are counted
    and left out, since a row nobody can look up is no use on a call list."""
    rows, unnamed, seen = [], 0, set()
    for el in elements:
        tags = el.get("tags") or {}
        segment = _segment_of(tags, segments)
        if not segment:
            continue
        name = str(tags.get("name") or "").strip()
        if not name:
            unnamed += 1
            continue
        phone, site = _phones(tags), _first(tags, _SITE_KEYS)
        # The same shop is sometimes mapped twice, as a point and as a building.
        twin = (name.lower(), re.sub(r"\D", "", phone) or normalize_domain(site))
        if twin[1] and twin in seen:
            continue
        seen.add(twin)
        street = " ".join(x for x in (str(tags.get("addr:street") or "").strip(),
                                      str(tags.get("addr:housenumber") or "").strip()) if x)
        rows.append({
            "segment": segment,
            "area": area,
            "name": name,
            "address": street,
            "town": _first(tags, ("addr:city", "addr:town", "addr:village", "addr:place")),
            "phone": phone,
            "email": _email(tags),
            "website": site,
            "status": "",
            "notes": "",
            "source": f"https://www.openstreetmap.org/{el.get('type')}/{el.get('id')}",
        })
    return rows, unnamed


def _blocked(row: dict, dnc) -> bool:
    if not dnc:
        return False
    domain = normalize_domain(row.get("website") or "")
    return bool((row.get("email") and do_not_contact_match(row["email"], dnc))
                or (domain and do_not_contact_match(f"x@{domain}", dnc)))


def apply_status(rows: list[dict], previous: dict[str, dict], dnc,
                 language: str, searched=None) -> list[dict]:
    """Give every row its contact status.

    What the operator typed in the last file wins (status and notes), then
    the do-not-contact list overrides it: "never contact" means never. A
    business the operator has worked on stays in the list even when
    OpenStreetMap no longer returns it, and so does every row of a segment
    or area this run didn't search (``searched(row)`` is false)."""
    fresh = NOT_CONTACTED.get(language, NOT_CONTACTED["en"])
    never = DO_NOT_CONTACT.get(language, DO_NOT_CONTACT["en"])
    out, found = [], set()
    for row in rows:
        old = previous.get(row["source"], {})
        row = {**row, "status": old.get("status") or fresh, "notes": old.get("notes") or ""}
        # A cell the source leaves empty keeps what the file had: a number
        # the operator typed in, or one another source filled.
        for field in _FILLABLE:
            row[field] = row.get(field) or old.get(field) or ""
        found.add(row["source"])
        out.append(row)
    untouched = {v.lower() for v in NOT_CONTACTED.values()} | {""}
    for source, old in previous.items():
        worked_on = (old.get("status") or "").strip().lower() not in untouched or old.get("notes")
        outside = searched is not None and not searched(old)
        if source not in found and (worked_on or outside):
            out.append({**{f: old.get(f) or "" for f in FIELDS}, "source": source,
                        "status": old.get("status") or fresh})
    for row in out:
        if _blocked(row, dnc):
            row["status"] = never
        elif (row["status"] or "").strip().lower() in _ALL_DNC and row["source"] in found:
            # Taken off the do-not-contact list since the last run.
            row["status"] = fresh
    return out


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFD", str(text or "").lower())
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _name_key(name: str) -> str:
    return _LEGAL_FORM_RE.sub("", _plain(name)).strip()


def _towns(town: str) -> set[str]:
    """A town under each of its names: "Elche/Elx" is both."""
    return {t for t in (_plain(part) for part in re.split(r"[/|]", str(town or ""))) if t}


def _numbers(phone: str) -> set[str]:
    """The last nine digits of every number in the cell."""
    out = set()
    for part in re.split(r" / |[;,]", str(phone or "")):
        digits = re.sub(r"\D", "", part)
        if len(digits) >= 9:
            out.add(digits[-9:])
    return out


def _same_business(a: dict, b: dict) -> bool:
    """Two rows from different sources that are one business: a shared phone
    number, unless they are in two different towns (a chain answers every
    branch on one number); or the same website in the same area; or the same
    name in the same town. A name alone is not enough, and neither is a
    shared host."""
    here, there = _towns(a.get("town")), _towns(b.get("town"))
    if _numbers(a.get("phone")) & _numbers(b.get("phone")):
        return not (here and there) or bool(here & there)
    site = normalize_domain(a.get("website") or "")
    if (site and site not in _SHARED_HOSTS and a.get("area") == b.get("area")
            and site == normalize_domain(b.get("website") or "")):
        return True
    name = _name_key(a.get("name"))
    return bool(name and name == _name_key(b.get("name")) and here & there)


def fold_duplicates(rows: list[dict], previous: dict[str, dict], is_mine) -> tuple[list[dict], int]:
    """(rows, folded): a business this run found for the first time that the
    file already has from another source is not listed twice. The row the
    operator already has keeps its place, status and notes, and takes what
    it lacked (a phone number, most often) from the new one. One row takes
    in one twin at most: a second match is somebody else and stays listed."""
    theirs = [r for r in rows if not is_mine(r)]
    out, taken = [], set()
    for row in rows:
        new = is_mine(row) and row["source"] not in previous
        twin = next((t for t in theirs if t["source"] not in taken
                     and _same_business(row, t)), None) if new else None
        if twin is None:
            out.append(row)
            continue
        for field in _FILLABLE:
            twin[field] = twin.get(field) or row.get(field) or ""
        taken.add(twin["source"])
    return out, len(taken)


def _cell(value) -> str:
    """Text from a public map must not run as a spreadsheet formula."""
    text = str(value or "")
    if _PLAIN_PHONE_RE.match(text):
        return text
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text


def to_csv(rows: list[dict], language: str = "en") -> str:
    header = _header(language)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow([header[f] for f in FIELDS])
    for row in rows:
        writer.writerow([_cell(row.get(f)) for f in FIELDS])
    return buf.getvalue()


def read_previous_text(text: str) -> dict[str, dict]:
    """The rows of an earlier list, by source link, whichever language wrote it."""
    back = {label: field for header in HEADERS.values() for field, label in header.items()}
    out = {}
    for raw in csv.DictReader(io.StringIO(text)):
        row = {back[k]: (v or "").strip() for k, v in raw.items() if k in back}
        # _cell's guard is not part of the value.
        row = {k: v[1:] if v.startswith("'") else v for k, v in row.items()}
        if row.get("source"):
            out[row["source"]] = row
    return out


def read_previous(path: Path) -> dict[str, dict]:
    """The rows of the last file written to ``path``, or none."""
    try:
        return read_previous_text(Path(path).read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, OSError, UnicodeError, csv.Error):
        return {}


async def build_list(config, *, only_segments=(), only_areas=(), previous=None,
                     client: httpx.AsyncClient | None = None,
                     progress=None) -> tuple[list[dict], dict]:
    """(rows, summary) for the segments and areas in ``config.lists``."""
    lists = getattr(config, "lists", None)
    areas = dict(getattr(lists, "areas", None) or {})
    segments = dict(getattr(lists, "segments", None) or {})
    if not areas or not segments:
        raise ListsError(
            "List-only mode needs lists.areas and lists.segments in the config file "
            "Sellbird reads (sellbird.local.yaml if it exists, else sellbird.yaml). "
            "See docs/lists.md.")
    for wanted, known, what in ((only_segments, segments, "segment"), (only_areas, areas, "area")):
        unknown = [w for w in wanted if w not in known]
        if unknown:
            raise ListsError(f"No {what} called {unknown[0]!r} in the config. "
                             f"It has: {', '.join(known)}.")
    if only_segments:
        segments = {k: v for k, v in segments.items() if k in only_segments}
    if only_areas:
        areas = {k: v for k, v in areas.items() if k in only_areas}

    tags = list(dict.fromkeys(t for wanted in segments.values() for t in wanted))
    language = language_of(config)
    from sellbird.register import _do_not_contact
    dnc = _do_not_contact(config)

    endpoints = tuple(getattr(lists, "overpass_endpoints", None) or ())
    owned = client is None
    client = client or httpx.AsyncClient()
    rows, unnamed, dated = [], 0, []
    # Areas no server answered for. They count as not searched: what the last
    # file has for them is kept, and the summary names them.
    failed: dict[str, str] = {}
    refused: dict[str, str] = {}
    try:
        for i, (area, code) in enumerate(areas.items()):
            if i:
                await asyncio.sleep(OpenStreetMap.MIN_INTERVAL)
            if progress:
                progress(area)
            query = build_query(code, tags, OpenStreetMap.SERVER_TIMEOUT)
            data = None
            for attempt in range(ROUNDS):
                if attempt:
                    await asyncio.sleep(OpenStreetMap.BACKOFF * attempt)
                try:
                    data = await _overpass(client, query, endpoints, refused)
                    break
                except ListsError as e:
                    failed[area] = str(e)
                    if len(refused) == len(endpoints or OpenStreetMap.ENDPOINTS):
                        break       # every server has said no: asking again changes nothing
            if data is None:
                continue
            failed.pop(area, None)
            stamp = str((data.get("osm3s") or {}).get("timestamp_osm_base") or "")[:10]
            if stamp:
                dated.append(stamp)
            found, skipped = rows_from_elements(data.get("elements") or [], area, segments)
            rows += found
            unnamed += skipped
    finally:
        if owned:
            await client.aclose()

    if failed and len(failed) == len(areas):
        raise ListsError(next(iter(failed.values())))
    mine = lambda r: str(r.get("source") or "").startswith(OSM_SOURCE)
    rows = apply_status(rows, previous or {}, dnc, language,
                        searched=lambda r: (mine(r) and r.get("segment") in segments
                                            and r.get("area") in areas
                                            and r.get("area") not in failed))
    rows, folded = fold_duplicates(rows, previous or {}, mine)
    order = {name: n for n, name in enumerate(dict(getattr(lists, "segments", None) or {}))}
    rows.sort(key=lambda r: (order.get(r["segment"], 99), r["area"], r["town"].lower(),
                             r["name"].lower()))
    summary = {
        "total": len(rows),
        "unnamed": unnamed,
        "by_segment_area": Counter((r["segment"], r["area"]) for r in rows),
        "with_phone": sum(1 for r in rows if r["phone"]),
        "with_email": sum(1 for r in rows if r["email"]),
        "with_website": sum(1 for r in rows if r["website"]),
        "do_not_contact": sum(1 for r in rows if (r["status"] or "").lower() in _ALL_DNC),
        # The oldest copy of the map any area was read from: a mirror can
        # lag months behind OpenStreetMap, and the list is only that fresh.
        "map_date": min(dated) if dated else "",
        "failed": failed,
        "folded": folded,
        "language": language,
    }
    return rows, summary


_TEXT = {
    "en": {
        "searching": "  Searching OpenStreetMap in {area}...",
        "done": "\n  List: {total} businesses → {out}",
        "with": "  With a phone number: {with_phone} · public email: {with_email} · website: {with_website}",
        "dnc": "  On your do-not-contact list: {do_not_contact}",
        "unnamed": "  Left out, mapped without a name: {unnamed}",
        "kept": "  Status and notes from the last file were kept.",
        "map_date": "  Map data as of {map_date}.",
        "failed": ("\n  NOT SEARCHED, no server answered: {areas}.\n"
                   "  Run it again in a few minutes: what the file already has is kept.\n"
                   "  Last answer: {why}"),
        "note": ("  OpenStreetMap only has what volunteers mapped: this is a start, not the\n"
                 "  whole market. Nothing was saved to the database and nobody was emailed.\n"),
    },
    "es": {
        "searching": "  Buscando en OpenStreetMap: {area}...",
        "done": "\n  Lista: {total} empresas → {out}",
        "with": "  Con teléfono: {with_phone} · correo público: {with_email} · web: {with_website}",
        "dnc": "  En tu lista de no contactar: {do_not_contact}",
        "unnamed": "  Fuera de la lista por estar en el mapa sin nombre: {unnamed}",
        "kept": "  Se han conservado el estado y las notas del archivo anterior.",
        "map_date": "  Datos del mapa a fecha de {map_date}.",
        "failed": ("\n  SIN BUSCAR, ningún servidor respondió: {areas}.\n"
                   "  Vuelve a lanzarlo en unos minutos: lo que ya hay en el archivo se conserva.\n"
                   "  Última respuesta: {why}"),
        "note": ("  OpenStreetMap solo tiene lo que han añadido sus voluntarios: es un punto de\n"
                 "  partida, no el mercado entero. No se ha guardado nada en la base de datos\n"
                 "  ni se ha escrito a nadie.\n"),
    },
}


def run_command(config, out: Path, only_segments=(), only_areas=()) -> int:
    """`sellbird lists`: build the list, write the CSV, print the summary."""
    language = language_of(config)
    text = _TEXT.get(language, _TEXT["en"])
    previous = read_previous(out)
    rows, summary = asyncio.run(build_list(
        config, only_segments=only_segments, only_areas=only_areas, previous=previous,
        progress=lambda area: print(text["searching"].format(area=area), flush=True)))
    out.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig so a spreadsheet opens accented names correctly.
    out.write_text(to_csv(rows, language), encoding="utf-8-sig", newline="")
    print(text["done"].format(total=summary["total"], out=out))
    for (segment, area), n in sorted(summary["by_segment_area"].items()):
        print(f"    {segment:<16} {area:<14} {n}")
    print(text["with"].format(**summary))
    if summary["do_not_contact"]:
        print(text["dnc"].format(**summary))
    if summary["unnamed"]:
        print(text["unnamed"].format(**summary))
    if previous:
        print(text["kept"])
    if summary["map_date"]:
        print(text["map_date"].format(**summary))
    print(text["note"])
    failed = summary.get("failed") or {}
    if failed:
        print(text["failed"].format(areas=", ".join(failed), why=list(failed.values())[-1][:300]))
        return 1
    return 0
