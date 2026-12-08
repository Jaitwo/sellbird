"""List-only mode from DataForSEO Business Listings: the paid source.

OpenStreetMap has the premises volunteers mapped, and for most of them no
phone number. DataForSEO sells Google Business data as a database: the same
kind of list, with the phone number on nearly every row. `sellbird lists
--source dataforseo` writes the same CSV from it.

It costs money, so the cost discipline of collectors/discover.py applies:

* ``--estimate`` prints the most a run can cost and calls nothing;
* the category names are checked against DataForSEO's own list first, which
  is free, so a misspelt category never costs a search;
* every search is sized to what is left under the spend cap, the bill is read
  back from each answer, and the run stops at the cap and names what it did
  not search;
* with DATAFORSEO_SANDBOX set the answers are invented sample data, so they
  go to a file of their own and never into the real list.

Like the free source, it stores nothing in the database. One search per
segment per area: a circle (DataForSEO has no boundaries), then the postcode
decides which businesses are in the area.
"""

from __future__ import annotations

import asyncio
import difflib
import logging
import re
from collections import Counter
from pathlib import Path

import httpx

from sellbird.collectors.discover import DataForSEOListings, _dfs_items
from sellbird.config import language_of
from sellbird.lists import (
    _ALL_DNC, _EMAIL_RE, ListsError, apply_status, fold_duplicates, read_previous,
    to_csv,
)

logger = logging.getLogger("sellbird.lists")

SOURCE = "https://www.google.com/maps?cid="
TASK_COST = DataForSEOListings.TASK_COST
ITEM_COST = DataForSEOListings.ITEM_COST
ENV_KEYS = DataForSEOListings.env_keys
HTTP_TIMEOUT = 60.0
_GONE = "closed_forever"


def _mine(row: dict) -> bool:
    return str(row.get("source") or "").startswith((SOURCE, "dataforseo:"))


def plan(config, only_segments=(), only_areas=()) -> list[dict]:
    """The searches a run makes, in order: one per segment per area."""
    paid = getattr(getattr(config, "lists", None), "dataforseo", None)
    areas = dict(getattr(paid, "areas", None) or {})
    segments = dict(getattr(paid, "segments", None) or {})
    if not areas or not segments:
        raise ListsError(
            "The DataForSEO source needs lists.dataforseo.areas and "
            "lists.dataforseo.segments in the config file Sellbird reads "
            "(sellbird.local.yaml if it exists, else sellbird.yaml). See docs/lists.md.")
    for wanted, known, what in ((only_segments, segments, "segment"), (only_areas, areas, "area")):
        unknown = [w for w in wanted if w not in known]
        if unknown:
            raise ListsError(f"No {what} called {unknown[0]!r} under lists.dataforseo. "
                             f"It has: {', '.join(known)}.")
    return [{"area": area, "segment": segment, "circle": where.circle,
             "postcodes": tuple(where.postcodes), "categories": list(cats)}
            for area, where in areas.items() if not only_areas or area in only_areas
            for segment, cats in segments.items() if not only_segments or segment in only_segments]


def worst_case(searches: list[dict], per_search: int) -> float:
    """The most the searches can cost: every one of them full."""
    return round(len(searches) * (TASK_COST + per_search * ITEM_COST), 4)


def _refusal(response: httpx.Response) -> str:
    if response.status_code == 401:
        return ("DataForSEO refused the login. DATAFORSEO_LOGIN is the email of the "
                "account and DATAFORSEO_PASSWORD is the API password shown under API "
                "Access in its dashboard, not the password you sign in with.")
    if response.status_code == 402:
        return "DataForSEO says the account has no balance left for this search."
    return f"DataForSEO answered HTTP {response.status_code}."


def _headers(env: dict) -> dict:
    return {"Authorization": f"Basic {DataForSEOListings()._auth(env)}",
            "Content-Type": "application/json"}


def _base(env: dict) -> str:
    return DataForSEOListings().base_url(env)


async def fetch_categories(client: httpx.AsyncClient, env: dict) -> dict[str, int]:
    """Every category DataForSEO knows, with how many businesses carry it.
    This call is free."""
    try:
        r = await client.get(f"{_base(env)}/business_data/business_listings/categories",
                             headers=_headers(env), timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as e:
        raise ListsError(f"DataForSEO could not be reached ({type(e).__name__}).") from e
    if r.status_code != 200:
        raise ListsError(_refusal(r))
    try:
        items = _dfs_items_all(r.json())
    except (ValueError, RuntimeError) as e:
        raise ListsError(f"DataForSEO did not return its category list: {e}") from e
    return {str(i.get("category_name") or ""): int(i.get("business_count") or 0)
            for i in items if i.get("category_name")}


def _dfs_items_all(payload: dict) -> list[dict]:
    """The categories answer has no ``items`` level: the result is the list."""
    if not isinstance(payload, dict):
        raise ValueError("an answer that is not a JSON object")
    if payload.get("status_code") not in (20000, None):
        raise RuntimeError(f"{payload.get('status_code')}: {payload.get('status_message')}")
    tasks = payload.get("tasks") or []
    task = tasks[0] if tasks else {}
    if task.get("status_code") not in (20000, None):
        raise RuntimeError(f"{task.get('status_code')}: {task.get('status_message')}")
    return [i for i in (task.get("result") or []) if isinstance(i, dict)]


def unknown_categories(wanted, known: dict[str, int]) -> dict[str, list[str]]:
    """Each wanted category DataForSEO doesn't have, with its nearest names."""
    names = list(known)
    return {c: difflib.get_close_matches(c, names, n=4, cutoff=0.6)
            for c in dict.fromkeys(wanted) if c not in known}


def _postcode(item: dict) -> str:
    info = item.get("address_info") or {}
    return re.sub(r"\s+", "", str(info.get("zip") or ""))


def _email(item: dict) -> str:
    for contact in item.get("contact_info") or []:
        value = str((contact or {}).get("value") or "").strip().lower()
        if _EMAIL_RE.match(value):
            return value
    return ""


def _closed(item: dict) -> bool:
    hours = (item.get("work_time") or {}).get("work_hours") or {}
    return hours.get("current_status") == _GONE


def row_from_item(item: dict, area: str, segment: str, postcodes=()) -> tuple[dict | None, str]:
    """(row, "") for a business to list, or (None, why) for one left out."""
    name = str(item.get("title") or "").strip()
    if not name:
        return None, "unnamed"
    if _closed(item):
        return None, "closed"
    code = _postcode(item)
    if postcodes and not code.startswith(tuple(postcodes)):
        return None, "outside"
    info = item.get("address_info") or {}
    street = str(info.get("address") or "").strip()
    address = ", ".join(x for x in (street, code) if x) or str(item.get("address") or "").strip()
    cid = str(item.get("cid") or "").strip()
    place = str(item.get("place_id") or "").strip()
    source = (SOURCE + cid) if cid else (f"dataforseo:{place}" if place else "")
    if not source:
        return None, "unnamed"
    return {
        "segment": segment,
        "area": area,
        "name": name,
        "address": address,
        "town": str(info.get("city") or "").strip(),
        "phone": str(item.get("phone") or "").strip(),
        "email": _email(item),
        "website": str(item.get("url") or "").strip(),
        "status": "",
        "notes": "",
        "source": source,
    }, ""


async def search(client: httpx.AsyncClient, env: dict, circle: str, categories: list[str],
                 limit: int) -> tuple[list[dict], float, int]:
    """(items, what it cost, how many exist) for one paid search."""
    payload = {"categories": categories, "location_coordinate": circle,
               "limit": limit, "order_by": ["rating.votes_count,desc"]}
    try:
        r = await client.post(f"{_base(env)}/business_data/business_listings/search/live",
                              headers=_headers(env), json=[payload], timeout=HTTP_TIMEOUT)
    except httpx.HTTPError as e:
        raise ListsError(f"DataForSEO could not be reached ({type(e).__name__}).") from e
    if r.status_code != 200:
        raise ListsError(_refusal(r))
    try:
        data = r.json()
        if not isinstance(data, dict):
            raise ValueError("an answer that is not a JSON object")
        items = _dfs_items(data)
    except (ValueError, RuntimeError) as e:
        raise ListsError(f"DataForSEO could not run the search: {e}") from e
    task = (data.get("tasks") or [{}])[0]
    result = ((task.get("result") or [None])[0]) or {}
    # The bill as DataForSEO states it. When an answer carries none, charge
    # the list price, so a silent answer can never read as free.
    cost = data.get("cost")
    if cost is None:
        cost = TASK_COST + ITEM_COST * len(items)
    return items, float(cost), int(result.get("total_count") or len(items))


async def build_list(config, env: dict, *, only_segments=(), only_areas=(), previous=None,
                     max_spend: float = 1.0, client: httpx.AsyncClient | None = None,
                     progress=None) -> tuple[list[dict], dict]:
    """(rows, summary). Spends at most ``max_spend`` dollars."""
    searches = plan(config, only_segments, only_areas)
    per_search = config.lists.dataforseo.max_per_search
    language = language_of(config)
    from sellbird.register import _do_not_contact
    dnc = _do_not_contact(config)

    owned = client is None
    client = client or httpx.AsyncClient()
    rows, seen = [], set()
    spent = 0.0
    left_out = Counter()
    # Searches that did not run, or did not finish. They count as not
    # searched: what the last file has for them is kept.
    failed: dict[tuple[str, str], str] = {}
    short: dict[tuple[str, str], tuple[int, int]] = {}
    try:
        # The sandbox answers with sample categories, not the real list.
        known = None if env.get("dataforseo_sandbox") else await fetch_categories(client, env)
        unknown = {} if known is None else unknown_categories(
            [c for s in searches for c in s["categories"]], known)
        if unknown:
            raise ListsError(
                "DataForSEO has no category called " + "; ".join(
                    f"{name!r}" + (f" (nearest: {', '.join(near)})" if near else "")
                    for name, near in unknown.items())
                + ". Nothing was searched or charged. "
                  "`sellbird lists --categories WORD` lists the names it has.")
        for n, one in enumerate(searches):
            pair = (one["area"], one["segment"])
            # Never ask for more than the cap still covers.
            affordable = int((max_spend - spent - TASK_COST) / ITEM_COST + 1e-9)
            if affordable < 1:
                failed[pair] = "the spend cap was reached"
                continue
            limit = min(per_search, affordable)
            if progress:
                progress(*pair)
            try:
                items, cost, total = await search(client, env, one["circle"],
                                                  one["categories"], limit)
            except ListsError as e:
                # A refused login or an empty balance fails every search alike,
                # so the run stops here rather than pay to hear it again.
                for later in searches[n:]:
                    failed[(later["area"], later["segment"])] = str(e)
                break
            spent = round(spent + cost, 6)
            if total > len(items):
                short[pair] = (len(items), total)
                if limit < per_search:
                    failed[pair] = "the spend cap cut this search short"
            for item in items:
                row, why = row_from_item(item, one["area"], one["segment"], one["postcodes"])
                if row is None:
                    left_out[why] += 1
                elif row["source"] not in seen:     # listed under its first segment
                    seen.add(row["source"])
                    rows.append(row)
    finally:
        if owned:
            await client.aclose()

    if failed and len(failed) == len(searches) and not rows:
        raise ListsError(next(iter(failed.values())))
    segments = {s["segment"] for s in searches}
    areas = {s["area"] for s in searches}
    rows = apply_status(rows, previous or {}, dnc, language,
                        searched=lambda r: (_mine(r) and r.get("segment") in segments
                                            and r.get("area") in areas
                                            and (r.get("area"), r.get("segment")) not in failed))
    rows, folded = fold_duplicates(rows, previous or {}, _mine)
    order = {name: n for n, name in enumerate(config.lists.dataforseo.segments)}
    rows.sort(key=lambda r: (order.get(r["segment"], 99), r["area"], r["town"].lower(),
                             r["name"].lower()))
    summary = {
        "total": len(rows),
        "found": len(seen),
        "by_segment_area": Counter((r["segment"], r["area"]) for r in rows),
        "with_phone": sum(1 for r in rows if r["phone"]),
        "with_email": sum(1 for r in rows if r["email"]),
        "with_website": sum(1 for r in rows if r["website"]),
        "do_not_contact": sum(1 for r in rows if (r["status"] or "").lower() in _ALL_DNC),
        "left_out": dict(left_out),
        "folded": folded,
        "spent": spent,
        "max_spend": max_spend,
        "failed": failed,
        "short": short,
        "language": language,
    }
    return rows, summary


_TEXT = {
    "en": {
        "need": ("The DataForSEO source is not ready: {names} is empty or still the template\n"
                 "placeholder in .env. Type the two lines there yourself (never into a chat):\n"
                 "  DATAFORSEO_LOGIN=      the email of the DataForSEO account\n"
                 "  DATAFORSEO_PASSWORD=   the API password from its dashboard (API Access)\n"
                 "Nothing was searched or charged."),
        "estimate": ("  {n} searches (one per segment per area), up to {per} businesses each.\n"
                     "  The most this can cost: ${worst:.2f}  (${task} a search + ${item} a business)\n"
                     "  You pay for the businesses that exist, usually far fewer. A run stops at\n"
                     "  --max-spend (${cap:.2f} unless you set it) and says what it did not search.\n"
                     "  Nothing was called."),
        "over": "  The most these searches can cost is ${worst:.2f}; the cap is ${cap:.2f}. The run stops at the cap.",
        "sandbox": ("  DATAFORSEO_SANDBOX is set: these are invented sample businesses, free of\n"
                    "  charge. They go to {out}, never into your real list."),
        "searching": "  Searching DataForSEO: {segment} in {area}...",
        "done": "\n  List: {total} businesses → {out}",
        "with": "  With a phone number: {with_phone} · public email: {with_email} · website: {with_website}",
        "spent": "  Spent: ${spent:.4f} of a ${max_spend:.2f} cap.",
        "dnc": "  On your do-not-contact list: {do_not_contact}",
        "left_out": "  Left out: {closed} closed for good, {outside} outside the area's postcodes, {unnamed} without a name.",
        "folded": "  Already in the file from another source, filled in rather than listed twice: {folded}",
        "kept": "  Status and notes from the last file were kept.",
        "short": "  More exist than were returned for {pairs}: raise lists.dataforseo.max_per_search to get them all.",
        "failed": ("\n  NOT SEARCHED: {pairs}.\n  Why: {why}\n"
                   "  What the file already has for them is kept."),
        "note": ("  This is Google Business data as DataForSEO last read it, not a live check:\n"
                 "  a number can be out of date. Nothing was saved to the database and nobody\n"
                 "  was emailed.\n"),
        "categories": "  {n} categories contain {word!r} (name, businesses worldwide). This call is free.",
        "none": "  DataForSEO has no category containing {word!r}. Try an English word: glass, window, interior, remodel.",
    },
    "es": {
        "need": ("La fuente DataForSEO no está lista: {names} está vacío o sigue con el texto de\n"
                 "plantilla en .env. Escribe tú las dos líneas en ese archivo (nunca en un chat):\n"
                 "  DATAFORSEO_LOGIN=      el correo de la cuenta de DataForSEO\n"
                 "  DATAFORSEO_PASSWORD=   la contraseña de API de su panel (API Access)\n"
                 "No se ha buscado ni cobrado nada."),
        "estimate": ("  {n} búsquedas (una por segmento y zona), hasta {per} empresas cada una.\n"
                     "  Lo máximo que puede costar: {worst:.2f} $  ({task} $ por búsqueda + {item} $ por empresa)\n"
                     "  Se paga por las empresas que existen, que suelen ser muchas menos. La pasada\n"
                     "  se para en --max-spend ({cap:.2f} $ si no pones otro) y dice qué no buscó.\n"
                     "  No se ha llamado a nada."),
        "over": "  Lo máximo que pueden costar estas búsquedas es {worst:.2f} $; el tope es {cap:.2f} $. La pasada se para en el tope.",
        "sandbox": ("  DATAFORSEO_SANDBOX está puesto: son empresas de ejemplo inventadas, gratis.\n"
                    "  Van a {out}, nunca a tu lista real."),
        "searching": "  Buscando en DataForSEO: {segment} en {area}...",
        "done": "\n  Lista: {total} empresas → {out}",
        "with": "  Con teléfono: {with_phone} · correo público: {with_email} · web: {with_website}",
        "spent": "  Gastado: {spent:.4f} $ de un tope de {max_spend:.2f} $.",
        "dnc": "  En tu lista de no contactar: {do_not_contact}",
        "left_out": "  Fuera de la lista: {closed} cerradas definitivamente, {outside} fuera de los códigos postales de la zona, {unnamed} sin nombre.",
        "folded": "  Ya estaban en el archivo por otra fuente; se han completado en vez de repetirse: {folded}",
        "kept": "  Se han conservado el estado y las notas del archivo anterior.",
        "short": "  Hay más de las que se han devuelto en {pairs}: sube lists.dataforseo.max_per_search para traerlas todas.",
        "failed": ("\n  SIN BUSCAR: {pairs}.\n  Motivo: {why}\n"
                   "  Lo que ya hay de ellas en el archivo se conserva."),
        "note": ("  Son datos de Google Business tal como DataForSEO los leyó la última vez, no\n"
                 "  una comprobación en vivo: un teléfono puede estar anticuado. No se ha guardado\n"
                 "  nada en la base de datos ni se ha escrito a nadie.\n"),
        "categories": "  {n} categorías contienen {word!r} (nombre, empresas en todo el mundo). Esta consulta es gratis.",
        "none": "  DataForSEO no tiene ninguna categoría que contenga {word!r}. Prueba una palabra en inglés: glass, window, interior, remodel.",
    },
}


def _missing(env: dict) -> list[str]:
    return DataForSEOListings().missing_keys(env)


def _pairs(keys) -> str:
    return ", ".join(f"{segment} / {area}" for area, segment in keys)


def run_command(config, out: Path, only_segments=(), only_areas=(), *, estimate=False,
                max_spend: float = 1.0, categories: str = "", env: dict | None = None) -> int:
    """`sellbird lists --source dataforseo`."""
    language = language_of(config)
    text = _TEXT.get(language, _TEXT["en"])
    if env is None:
        from sellbird.config import load_env
        env = load_env().model_dump()

    if categories:
        missing = _missing(env)
        if missing:
            print(text["need"].format(names=", ".join(k.upper() for k in missing)))
            return 1
        word = categories.strip().lower()

        async def _list():
            async with httpx.AsyncClient() as client:
                return await fetch_categories(client, env)
        found = sorted(((n, c) for n, c in asyncio.run(_list()).items() if word in n),
                       key=lambda x: -x[1])
        if not found:
            print(text["none"].format(word=word))
            return 1
        print(text["categories"].format(n=len(found), word=word))
        for name, count in found[:60]:
            print(f"    {name:<44} {count}")
        return 0

    searches = plan(config, only_segments, only_areas)
    per_search = config.lists.dataforseo.max_per_search
    worst = worst_case(searches, per_search)
    if estimate:
        print(text["estimate"].format(n=len(searches), per=per_search, worst=worst,
                                      task=TASK_COST, item=ITEM_COST, cap=max_spend))
        return 0
    if max_spend <= 0:
        raise ListsError("--max-spend must be more than 0.")
    missing = _missing(env)
    if missing:
        print(text["need"].format(names=", ".join(k.upper() for k in missing)))
        return 1
    if env.get("dataforseo_sandbox"):
        out = out.with_name(f"{out.stem}.sandbox{out.suffix}")
        print(text["sandbox"].format(out=out))
    elif worst > max_spend:
        print(text["over"].format(worst=worst, cap=max_spend))

    previous = read_previous(out)
    rows, summary = asyncio.run(build_list(
        config, env, only_segments=only_segments, only_areas=only_areas, previous=previous,
        max_spend=max_spend,
        progress=lambda area, segment: print(
            text["searching"].format(area=area, segment=segment), flush=True)))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(to_csv(rows, language), encoding="utf-8-sig", newline="")
    print(text["done"].format(total=summary["total"], out=out))
    for (segment, area), n in sorted(summary["by_segment_area"].items()):
        print(f"    {segment:<16} {area:<14} {n}")
    print(text["with"].format(**summary))
    print(text["spent"].format(**summary))
    if summary["do_not_contact"]:
        print(text["dnc"].format(**summary))
    left = summary["left_out"]
    if left:
        print(text["left_out"].format(closed=left.get("closed", 0), outside=left.get("outside", 0),
                                      unnamed=left.get("unnamed", 0)))
    if summary["folded"]:
        print(text["folded"].format(**summary))
    if previous:
        print(text["kept"])
    failed = summary["failed"]
    only_short = [pair for pair in summary["short"] if pair not in failed]
    if only_short:
        print(text["short"].format(pairs=_pairs(only_short)))
    print(text["note"])
    if failed:
        print(text["failed"].format(pairs=_pairs(failed), why=list(failed.values())[-1][:300]))
        return 1
    return 0
