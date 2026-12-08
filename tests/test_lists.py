"""List-only mode: a call-and-visit CSV from OpenStreetMap that stores nothing."""

import csv
import io
import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from sellbird import lists as L
from sellbird.config import ComplianceConfig, ListsConfig

SEGMENTS = {
    "glazier": ["craft=glaziery", "shop=glaziery"],
    "builder": ["craft=builder"],
}
AREAS = {"Northshire": "XX-N", "Southshire": "XX-S"}


def config(language="en", dnc=(), endpoints=()):
    return SimpleNamespace(
        language=language,
        lists=ListsConfig(areas=AREAS, segments=SEGMENTS, overpass_endpoints=list(endpoints)),
        compliance=SimpleNamespace(do_not_contact=list(dnc)),
    )


def el(id_, tags, type_="node"):
    return {"type": type_, "id": id_, "tags": tags}


NORTH = [
    el(1, {"craft": "glaziery", "name": "Clearview Glass", "phone": "+00 555 0100",
           "contact:email": "Hello@Clearview.example", "website": "https://clearview.example",
           "addr:street": "Mill Lane", "addr:housenumber": "4", "addr:city": "Northton"}),
    # The same shop mapped a second time, as a building.
    el(2, {"shop": "glaziery", "name": "Clearview Glass", "contact:phone": "+00 555 0100"},
       type_="way"),
    el(3, {"craft": "builder", "name": "=Stonework Ltd", "contact:website": "stonework.example"}),
    el(4, {"craft": "builder"}),                       # mapped without a name
    el(5, {"craft": "carpenter", "name": "Not Asked For"}),
]
SOUTH = [
    el(6, {"craft": "builder;glaziery", "name": "Twin Trades", "phone": "555 0111; 555 0112",
           "email": "not-an-address"}),
]


def overpass(by_code, stamp="2026-01-02T03:04:05Z", seen=None):
    def handler(request):
        body = request.content.decode()
        if seen is not None:
            seen.append((request.url.host, body))
        for code, elements in by_code.items():
            if f'"ISO3166-2"="{code}"' in body:
                return httpx.Response(200, json={
                    "osm3s": {"timestamp_osm_base": stamp}, "elements": elements})
        return httpx.Response(200, json={"elements": []})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def no_sleep(_seconds):
        return None
    monkeypatch.setattr(L.asyncio, "sleep", no_sleep)


async def build(cfg=None, previous=None, by_code=None, **kw):
    client = overpass(by_code or {"XX-N": NORTH, "XX-S": SOUTH})
    async with client:
        return await L.build_list(cfg or config(), previous=previous, client=client, **kw)


@pytest.mark.asyncio
async def test_one_row_per_named_business_with_what_the_map_publishes():
    rows, summary = await build()
    by_name = {r["name"]: r for r in rows}
    assert set(by_name) == {"Clearview Glass", "=Stonework Ltd", "Twin Trades"}
    shop = by_name["Clearview Glass"]
    assert shop == {
        "segment": "glazier", "area": "Northshire", "name": "Clearview Glass",
        "address": "Mill Lane 4", "town": "Northton", "phone": "+00 555 0100",
        "email": "hello@clearview.example", "website": "https://clearview.example",
        "status": "Not contacted", "notes": "",
        "source": "https://www.openstreetmap.org/node/1",
    }
    assert summary["total"] == 3 and summary["unnamed"] == 1
    assert summary["with_phone"] == 2 and summary["with_email"] == 1
    assert summary["by_segment_area"][("builder", "Northshire")] == 1
    assert summary["map_date"] == "2026-01-02"


@pytest.mark.asyncio
async def test_two_numbers_are_both_kept_and_a_bad_address_is_dropped():
    rows, _ = await build()
    twin = next(r for r in rows if r["name"] == "Twin Trades")
    assert twin["phone"] == "555 0111 / 555 0112"
    assert twin["email"] == ""
    # It fits both segments; the first one in the config wins.
    assert twin["segment"] == "glazier" and twin["area"] == "Southshire"


@pytest.mark.asyncio
async def test_one_request_per_area_asking_for_every_tag_once():
    seen = []
    client = overpass({"XX-N": NORTH, "XX-S": SOUTH}, seen=seen)
    async with client:
        await L.build_list(config(endpoints=["https://overpass.example/api/interpreter"]),
                           client=client)
    assert [host for host, _ in seen] == ["overpass.example", "overpass.example"]
    body = seen[0][1]
    assert 'area["ISO3166-2"="XX-N"]->.a;' in body
    assert body.count('nwr["craft"="glaziery"](area.a);') == 1
    assert 'nwr["craft"="builder"](area.a);' in body and body.endswith("out tags center;")


@pytest.mark.asyncio
async def test_only_the_segments_and_areas_asked_for():
    rows, _ = await build(only_segments=("builder",), only_areas=("Northshire",))
    assert [r["name"] for r in rows] == ["=Stonework Ltd"]
    with pytest.raises(L.ListsError, match="No segment called 'plumber'"):
        await build(only_segments=("plumber",))


@pytest.mark.asyncio
async def test_no_areas_or_segments_says_what_to_set():
    empty = SimpleNamespace(language="en", lists=ListsConfig(), compliance=None)
    with pytest.raises(L.ListsError, match="lists.areas and lists.segments"):
        await L.build_list(empty)


@pytest.mark.asyncio
async def test_do_not_contact_marks_by_domain_and_by_address():
    rows, summary = await build(config(dnc=["clearview.example"]))
    status = {r["name"]: r["status"] for r in rows}
    assert status["Clearview Glass"] == "Do not contact"
    assert status["Twin Trades"] == "Not contacted"
    assert summary["do_not_contact"] == 1


@pytest.mark.asyncio
async def test_a_second_run_keeps_what_the_operator_typed():
    first, _ = await build(config("es"))
    for row in first:
        if row["name"] == "Twin Trades":
            row["status"], row["notes"] = "Llamado", "Volver a llamar el lunes"
        if row["name"] == "=Stonework Ltd":
            row["notes"] = "Solo por la tarde"
    previous = L.read_previous_text(L.to_csv(first, "es"))
    # Next time the map no longer has two of them.
    rows, _ = await build(config("es"), previous=previous, by_code={"XX-N": NORTH[:2]})
    kept = {r["name"]: (r["status"], r["notes"]) for r in rows}
    assert kept == {
        "Clearview Glass": ("Sin contactar", ""),
        "Twin Trades": ("Llamado", "Volver a llamar el lunes"),
        "=Stonework Ltd": ("Sin contactar", "Solo por la tarde"),
    }


@pytest.mark.asyncio
async def test_searching_one_area_leaves_the_rest_of_the_file_alone():
    everything, _ = await build()
    previous = L.read_previous_text(L.to_csv(everything))
    rows, summary = await build(previous=previous, only_areas=("Southshire",),
                                by_code={"XX-S": SOUTH})
    assert sorted(r["name"] for r in rows) == sorted(r["name"] for r in everything)
    assert summary["total"] == 3


@pytest.mark.asyncio
async def test_do_not_contact_wins_over_a_typed_status_and_lifts_when_removed():
    first, _ = await build()
    first[0]["status"] = "Called"
    name = first[0]["name"]
    assert name == "Clearview Glass"
    previous = L.read_previous_text(L.to_csv(first))
    rows, _ = await build(config(dnc=["hello@clearview.example"]), previous=previous)
    assert rows[0]["status"] == "Do not contact"
    again, _ = await build(previous=L.read_previous_text(L.to_csv(rows)))
    assert again[0]["status"] == "Not contacted"


@pytest.mark.asyncio
async def test_csv_headers_follow_the_language_and_cells_cannot_run():
    rows, _ = await build(config("es"))
    text = L.to_csv(rows, "es")
    parsed = list(csv.DictReader(io.StringIO(text)))
    assert list(parsed[0]) == ["segmento", "provincia", "nombre", "direccion", "localidad",
                               "telefono", "correo_publico", "web", "estado_contacto",
                               "notas", "fuente"]
    by_name = {r["nombre"]: r for r in parsed}
    # A name from a public map that starts like a formula is written as text...
    assert "'=Stonework Ltd" in by_name
    # ...and a phone number that starts with "+" is left as it is.
    assert by_name["Clearview Glass"]["telefono"] == "+00 555 0100"
    assert by_name["Clearview Glass"]["estado_contacto"] == "Sin contactar"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer,said,times", [
    # Blocked in so many words: asked once, never again, for either area.
    (httpx.Response(200, json={"error": "You are blocked from this server."}), "You are blocked", 1),
    # A hiccup: every mirror is asked again, ROUNDS times for each area.
    (httpx.Response(200, text="<html><body>runtime error</body></html>"), "not JSON", L.ROUNDS * 2),
    (httpx.Response(429, text="slow down"), "HTTP 429", L.ROUNDS * 2),
])
async def test_a_mirror_that_refuses_is_never_read_as_nobody_here(answer, said, times):
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        return answer

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = config(endpoints=["https://one.example/api/interpreter",
                            "https://two.example/api/interpreter"])
    async with client:
        with pytest.raises(L.ListsError, match=said):
            await L.build_list(cfg, client=client)
    assert hosts.count("one.example") == times and hosts.count("two.example") == times


@pytest.mark.asyncio
async def test_the_next_mirror_answers_when_the_first_refuses():
    def handler(request):
        if request.url.host == "one.example":
            return httpx.Response(200, json={"error": "You are blocked from this server."})
        return httpx.Response(200, json={"elements": NORTH})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = config(endpoints=["https://one.example/api/interpreter",
                            "https://two.example/api/interpreter"])
    async with client:
        rows, _ = await L.build_list(cfg, client=client, only_areas=("Northshire",))
    assert len(rows) == 2


@pytest.mark.asyncio
async def test_a_mirror_that_fails_once_is_asked_again():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(504, text="busy")
        return httpx.Response(200, json={"elements": NORTH})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = config(endpoints=["https://one.example/api/interpreter"])
    async with client:
        rows, summary = await L.build_list(cfg, client=client, only_areas=("Northshire",))
    assert len(rows) == 2 and len(calls) == 2 and summary["failed"] == {}


@pytest.mark.asyncio
async def test_an_area_nobody_answered_for_is_named_and_its_old_rows_are_kept():
    everything, _ = await build()
    previous = L.read_previous_text(L.to_csv(everything))

    def handler(request):
        if '"ISO3166-2"="XX-S"' in request.content.decode():
            return httpx.Response(504, text="busy")
        return httpx.Response(200, json={"elements": NORTH})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with client:
        rows, summary = await L.build_list(config(), previous=previous, client=client)
    assert list(summary["failed"]) == ["Southshire"]
    assert "HTTP 504" in summary["failed"]["Southshire"]
    # Twin Trades is in the area that failed: it is still in the list.
    assert sorted(r["name"] for r in rows) == sorted(r["name"] for r in everything)


@pytest.mark.asyncio
async def test_a_search_overpass_could_not_finish_is_an_error_not_a_short_list():
    def handler(request):
        return httpx.Response(200, json={
            "elements": NORTH[:1],
            "remark": "runtime error: Query timed out in \"query\" at line 1 after 91 seconds."})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with client:
        with pytest.raises(L.ListsError, match="could not finish"):
            await L.build_list(config(), client=client)


def test_run_command_writes_the_file_and_nothing_else(tmp_path, monkeypatch, capsys):
    async def fake_build(cfg, **kw):
        kw["progress"]("Northshire")
        rows = [{"segment": "glazier", "area": "Northshire", "name": "Clearview Glass",
                 "address": "", "town": "", "phone": "", "email": "", "website": "",
                 "status": "Sin contactar", "notes": "", "source": "https://osm.example/node/1"}]
        return rows, {"total": 1, "unnamed": 0, "with_phone": 0, "with_email": 0,
                      "with_website": 0, "do_not_contact": 0, "map_date": "2026-01-02",
                      "failed": dict(failed),
                      "by_segment_area": {("glazier", "Northshire"): 1}, "language": "es"}

    failed = {}
    monkeypatch.setattr(L, "build_list", fake_build)
    out = tmp_path / "exports" / "lists.csv"
    assert L.run_command(config("es"), out) == 0
    assert out.read_text(encoding="utf-8-sig").splitlines()[0].startswith("segmento,provincia,nombre")
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["lists.csv"]
    printed = capsys.readouterr().out
    failed["Southshire"] = "one.example: HTTP 504"
    assert L.run_command(config("es"), out) == 1
    assert "SIN BUSCAR, ningún servidor respondió: Southshire" in capsys.readouterr().out
    assert "Lista: 1 empresas" in printed and "ni se ha escrito a nadie" in " ".join(printed.split()).lower()


@pytest.mark.parametrize("field,value", [
    ("areas", {"Northshire": "northshire"}),
    ("segments", {"glazier": ["glaziery"]}),
    ("segments", {"glazier": ['craft=glaziery"];node(1);out;//']}),
    ("segments", {"glazier": []}),
    ("overpass_endpoints", ["overpass.example"]),
])
def test_config_lets_nothing_else_into_the_query(field, value):
    with pytest.raises(ValidationError):
        ListsConfig(**{field: value})


def test_config_tidies_codes_and_tags():
    cfg = ListsConfig(areas={" Alicante ": "es-a"}, segments={"glazier": "Craft=Glaziery"})
    assert cfg.areas == {"Alicante": "ES-A"} and cfg.segments == {"glazier": ["craft=glaziery"]}
    assert json.loads(ComplianceConfig().model_dump_json())["require_postal_address"] is True
