"""List-only mode from the paid source: `sellbird lists --source dataforseo`."""

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from sellbird import lists as L
from sellbird import lists_dataforseo as D
from sellbird.config import ListsConfig

ENV = {"dataforseo_login": "owner@seller.example", "dataforseo_password": "api-pass-not-real",
       "dataforseo_sandbox": ""}
NORTH, SOUTH = "10.5,20.5,40", "11.5,21.5,40"
_RealClient = httpx.AsyncClient
KNOWN = {"glass_shop": 900, "glazier": 400, "remodeler": 700, "glass_repair_service": 50}


def config(language="en", dnc=(), per_search=300, segments=None):
    return SimpleNamespace(
        language=language,
        lists=ListsConfig(dataforseo={
            "areas": {"Northshire": {"circle": NORTH, "postcodes": ["10"]},
                      "Southshire": {"circle": SOUTH, "postcodes": ["20"]}},
            "segments": segments or {"glazier": ["glass_shop", "glazier"],
                                     "builder": ["remodeler"]},
            "max_per_search": per_search}),
        compliance=SimpleNamespace(do_not_contact=list(dnc)),
    )


def biz(cid, title, zip_="10001", city="Northton", phone="+00 555 0100", url="", **extra):
    return {"type": "business_listing", "title": title, "cid": str(cid), "phone": phone,
            "url": url, "address": f"1 Mill Lane, {zip_} {city}",
            "address_info": {"address": "1 Mill Lane", "city": city, "zip": zip_,
                             "country_code": "XX"}, **extra}


CLEARVIEW = biz(1, "Clearview Glass", url="https://clearview.example",
                contact_info=[{"type": "telephone", "value": "+005550100"},
                              {"type": "mail", "value": "Hello@Clearview.example"}])
GONE = biz(2, "Shut Glass", work_time={"work_hours": {"current_status": "closed_forever"}})
NEXT_DOOR = biz(3, "Over The Border Glass", zip_="30001", city="Elsewhere")
NAMELESS = biz(4, "")
STONEWORK = biz(5, "Stonework Ltd", phone="+00 555 0200")
TWIN = biz(6, "Twin Trades", zip_="20001", city="Southton", phone="+00 555 0300")

FOUND = {
    (NORTH, "glass_shop"): [CLEARVIEW, GONE, NEXT_DOOR, NAMELESS],
    (NORTH, "remodeler"): [STONEWORK, CLEARVIEW],
    (SOUTH, "glass_shop"): [TWIN],
    (SOUTH, "remodeler"): [],
}


def envelope(result, cost=0.0, code=20000, message="Ok."):
    return {"status_code": 20000, "cost": cost,
            "tasks": [{"status_code": code, "status_message": message, "result": result}]}


def api(found=None, calls=None, known=KNOWN, bill=True, total=None, status=200):
    """A DataForSEO that knows ``known`` categories and has ``found`` businesses."""
    found = FOUND if found is None else found
    calls = [] if calls is None else calls

    def handler(request):
        if request.method == "GET":
            calls.append(("categories", request.url.host))
            return httpx.Response(status, json=envelope(
                [{"category_name": n, "business_count": c} for n, c in known.items()]))
        task = json.loads(request.content)[0]
        calls.append(("search", task))
        if status != 200:
            return httpx.Response(status, json={})
        items = found.get((task["location_coordinate"], task["categories"][0]), [])
        sent = items[:task["limit"]]
        answer = envelope([{"total_count": total or len(items), "count": len(sent),
                            "items": sent}],
                          cost=round(D.TASK_COST + D.ITEM_COST * len(sent), 6))
        if not bill:
            answer.pop("cost")
        return httpx.Response(200, json=answer)
    return _RealClient(transport=httpx.MockTransport(handler)), calls


async def build(cfg=None, previous=None, env=ENV, **kw):
    api_kw = {k: kw.pop(k) for k in ("found", "calls", "known", "bill", "total", "status")
              if k in kw}
    client, calls = api(**api_kw)
    async with client:
        rows, summary = await D.build_list(cfg or config(), env, previous=previous,
                                           client=client, **kw)
    return rows, summary, calls


def by_name(rows):
    return {r["name"]: r for r in rows}


@pytest.mark.asyncio
async def test_one_row_per_business_with_the_phone_the_listing_carries():
    rows, summary, _ = await build()
    assert [r["name"] for r in rows] == ["Clearview Glass", "Twin Trades", "Stonework Ltd"]
    assert by_name(rows)["Clearview Glass"] == {
        "segment": "glazier", "area": "Northshire", "name": "Clearview Glass",
        "address": "1 Mill Lane, 10001", "town": "Northton", "phone": "+00 555 0100",
        "email": "hello@clearview.example", "website": "https://clearview.example",
        "status": "Not contacted", "notes": "", "source": "https://www.google.com/maps?cid=1"}
    assert summary["with_phone"] == 3 and summary["total"] == 3


@pytest.mark.asyncio
async def test_closed_for_good_outside_the_postcodes_and_nameless_are_left_out():
    _, summary, _ = await build()
    assert summary["left_out"] == {"closed": 1, "outside": 1, "unnamed": 1}


@pytest.mark.asyncio
async def test_a_business_in_two_segments_is_listed_once_under_the_first():
    rows, _, _ = await build()
    assert [r["segment"] for r in rows if r["name"] == "Clearview Glass"] == ["glazier"]


@pytest.mark.asyncio
async def test_one_search_per_segment_per_area_after_a_free_category_check():
    _, _, calls = await build()
    assert calls[0][0] == "categories"
    searches = [c[1] for c in calls[1:]]
    assert [(s["location_coordinate"], s["categories"]) for s in searches] == [
        (NORTH, ["glass_shop", "glazier"]), (NORTH, ["remodeler"]),
        (SOUTH, ["glass_shop", "glazier"]), (SOUTH, ["remodeler"])]
    assert all(s["limit"] == 300 for s in searches)


@pytest.mark.asyncio
async def test_a_category_dataforseo_does_not_have_costs_nothing():
    cfg = config(segments={"glazier": ["glas_shop"]})
    with pytest.raises(L.ListsError) as e:
        await build(cfg)
    assert "'glas_shop'" in str(e.value) and "glass_shop" in str(e.value)
    assert "Nothing was searched or charged" in str(e.value)
    client, calls = api()
    async with client:
        with pytest.raises(L.ListsError):
            await D.build_list(cfg, ENV, client=client)
    assert [c[0] for c in calls] == ["categories"]


@pytest.mark.asyncio
async def test_the_run_never_spends_past_the_cap_and_names_what_it_skipped():
    many = {(NORTH, "glass_shop"): [biz(100 + n, f"Glass {n}") for n in range(40)],
            (NORTH, "remodeler"): [biz(200 + n, f"Build {n}") for n in range(40)]}
    previous = {"https://www.google.com/maps?cid=900": {
        "segment": "builder", "area": "Southshire", "name": "Kept From Last Time",
        "status": "Not contacted", "notes": "", "source": "https://www.google.com/maps?cid=900"}}
    cap = 0.05
    rows, summary, calls = await build(found=many, previous=previous, max_spend=cap)
    limits = [c[1]["limit"] for c in calls[1:]]
    # 0.05 covers one search fee and 105 rows; once 40 are paid for, one more
    # fee and 32 rows, and nothing after that.
    assert limits == [105, 32]
    assert summary["spent"] <= cap
    assert summary["failed"] == {
        ("Northshire", "builder"): "the spend cap cut this search short",
        ("Southshire", "glazier"): "the spend cap was reached",
        ("Southshire", "builder"): "the spend cap was reached"}
    # A search that did not run retires nothing.
    assert "Kept From Last Time" in by_name(rows)


@pytest.mark.asyncio
async def test_an_answer_with_no_bill_is_charged_at_the_list_price():
    _, summary, _ = await build(bill=False)
    assert summary["spent"] == pytest.approx(4 * D.TASK_COST + 7 * D.ITEM_COST)


@pytest.mark.asyncio
async def test_more_than_were_returned_is_said():
    _, summary, _ = await build(total=5000)
    assert summary["short"][("Northshire", "glazier")] == (4, 5000)
    assert not summary["failed"]


@pytest.mark.asyncio
async def test_a_refused_login_stops_at_the_first_search_and_keeps_the_secret():
    client, calls = api(status=401)
    async with client:
        with pytest.raises(L.ListsError) as e:
            await D.build_list(config(), ENV, client=client)
    assert "refused the login" in str(e.value)
    assert ENV["dataforseo_password"] not in str(e.value)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_a_search_dataforseo_could_not_run_is_an_error_not_an_empty_list():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=envelope(
                [{"category_name": n, "business_count": 1} for n in KNOWN]))
        return httpx.Response(200, json=envelope(None, code=40501,
                                                 message="Invalid Field: 'location_coordinate'."))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    async with client:
        with pytest.raises(L.ListsError) as e:
            await D.build_list(config(), ENV, client=client)
    assert "40501" in str(e.value) and "location_coordinate" in str(e.value)


@pytest.mark.asyncio
async def test_a_business_the_file_has_from_the_map_is_filled_in_not_listed_twice():
    osm = "https://www.openstreetmap.org/node/"
    previous = {
        # Same phone number, written another way: one business.
        osm + "1": {"segment": "glazier", "area": "Northshire", "name": "Clearview",
                    "town": "", "phone": "005550100", "status": "Called", "notes": "ask for Sam",
                    "source": osm + "1"},
        # Same name in the same town, no number yet.
        osm + "2": {"segment": "builder", "area": "Northshire", "name": "Stonework Ltd.",
                    "town": "Northton", "phone": "", "status": "Not contacted", "notes": "",
                    "source": osm + "2"},
        # Same name, another town: somebody else.
        osm + "3": {"segment": "glazier", "area": "Southshire", "name": "Twin Trades",
                    "town": "Farville", "phone": "", "status": "Not contacted", "notes": "",
                    "source": osm + "3"},
        # On the map only.
        osm + "4": {"segment": "glazier", "area": "Northshire", "name": "Map Only Glass",
                    "status": "Not contacted", "notes": "", "source": osm + "4"},
    }
    rows, summary, _ = await build(previous=previous)
    assert summary["folded"] == 2
    assert sorted(r["source"] for r in rows) == sorted(
        [osm + "1", osm + "2", osm + "3", osm + "4", "https://www.google.com/maps?cid=6"])
    clearview = next(r for r in rows if r["source"] == osm + "1")
    assert (clearview["status"], clearview["notes"]) == ("Called", "ask for Sam")
    assert clearview["website"] == "https://clearview.example" and clearview["town"] == "Northton"
    stonework = next(r for r in rows if r["source"] == osm + "2")
    assert stonework["phone"] == "+00 555 0200"
    assert next(r for r in rows if r["source"] == osm + "3")["phone"] == ""


@pytest.mark.asyncio
async def test_a_second_run_keeps_what_the_operator_typed():
    source = "https://www.google.com/maps?cid=6"
    previous = {source: {"segment": "glazier", "area": "Southshire", "name": "Twin Trades",
                         "email": "typed@twin.example", "status": "Visited",
                         "notes": "wants a sample", "source": source}}
    row = by_name((await build(previous=previous))[0])["Twin Trades"]
    assert (row["status"], row["notes"], row["email"]) == (
        "Visited", "wants a sample", "typed@twin.example")


@pytest.mark.asyncio
async def test_do_not_contact_marks_the_row():
    rows, summary, _ = await build(config(dnc=["clearview.example"]))
    assert by_name(rows)["Clearview Glass"]["status"] == "Do not contact"
    assert summary["do_not_contact"] == 1


@pytest.mark.asyncio
async def test_only_the_segments_and_areas_asked_for():
    rows, _, calls = await build(only_segments=("builder",), only_areas=("Northshire",))
    assert [(r["name"], r["segment"]) for r in rows] == [
        ("Clearview Glass", "builder"), ("Stonework Ltd", "builder")]
    assert len(calls) == 2
    with pytest.raises(L.ListsError, match="No area called 'Nowhere'"):
        await build(only_areas=("Nowhere",))


def test_no_areas_or_segments_says_what_to_set():
    empty = SimpleNamespace(language="en", lists=ListsConfig())
    with pytest.raises(L.ListsError, match="lists.dataforseo.areas"):
        D.plan(empty)


def no_network(monkeypatch):
    def explode(*a, **kw):
        raise AssertionError("the network was touched")
    monkeypatch.setattr(D.httpx, "AsyncClient", explode)


def test_estimate_prints_the_most_it_can_cost_and_calls_nothing(tmp_path, monkeypatch, capsys):
    no_network(monkeypatch)
    out = tmp_path / "lists.csv"
    assert D.run_command(config("es", per_search=100), out, estimate=True, env={}) == 0
    printed = capsys.readouterr().out
    # Four searches, each a fee and up to a hundred businesses.
    assert "4 búsquedas" in printed and "0.19 $" in printed
    assert "No se ha llamado a nada" in printed and not out.exists()


def test_without_the_keys_nothing_is_called(tmp_path, monkeypatch, capsys):
    no_network(monkeypatch)
    env = {"dataforseo_login": "", "dataforseo_password": "your_api_key_here"}
    assert D.run_command(config(), tmp_path / "lists.csv", env=env) == 1
    printed = capsys.readouterr().out
    assert "DATAFORSEO_LOGIN, DATAFORSEO_PASSWORD" in printed
    assert "Nothing was searched or charged" in printed
    assert D.run_command(config(), tmp_path / "lists.csv", env=env, categories="glass") == 1


def patched_client(monkeypatch, **kw):
    calls = []
    monkeypatch.setattr(D.httpx, "AsyncClient", lambda *a, **k: api(calls=calls, **kw)[0])
    return calls


def test_run_command_writes_the_file_and_says_what_it_spent(tmp_path, monkeypatch, capsys):
    patched_client(monkeypatch)
    out = tmp_path / "exports" / "lists.csv"
    assert D.run_command(config("es"), out, env=ENV) == 0
    lines = out.read_text(encoding="utf-8-sig").splitlines()
    assert lines[0].startswith("segmento,provincia,nombre") and len(lines) == 4
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == ["lists.csv"]
    printed = " ".join(capsys.readouterr().out.split())
    assert "Lista: 3 empresas" in printed and "Con teléfono: 3" in printed
    assert "Gastado: 0.0505 $ de un tope de 1.00 $" in printed
    assert "1 cerradas definitivamente, 1 fuera de los códigos postales" in printed
    assert "ni se ha escrito a nadie" in printed
    assert ENV["dataforseo_password"] not in printed


def test_the_sandbox_writes_its_sample_data_to_a_file_of_its_own(tmp_path, monkeypatch, capsys):
    calls = patched_client(monkeypatch, known={})
    real = tmp_path / "lists.csv"
    real.write_text("mine", encoding="utf-8")
    assert D.run_command(config(), real, env={**ENV, "dataforseo_sandbox": "1"}) == 0
    assert real.read_text(encoding="utf-8") == "mine"
    assert (tmp_path / "lists.sandbox.csv").exists()
    assert {c[1] for c in calls if c[0] == "categories"} == set()
    assert "invented sample businesses" in capsys.readouterr().out


def test_categories_lists_the_names_that_contain_the_word(tmp_path, monkeypatch, capsys):
    calls = patched_client(monkeypatch)
    assert D.run_command(config(), tmp_path / "x.csv", env=ENV, categories="Glass") == 0
    printed = capsys.readouterr().out
    assert printed.index("glass_shop") < printed.index("glass_repair_service")
    assert "remodeler" not in printed and [c[0] for c in calls] == ["categories"]
    assert D.run_command(config(), tmp_path / "x.csv", env=ENV, categories="zzz") == 1


@pytest.mark.asyncio
async def test_the_free_source_leaves_the_paid_rows_in_the_file():
    paid = "https://www.google.com/maps?cid=6"
    previous = {paid: {"segment": "glazier", "area": "Northshire", "name": "From Google",
                       "status": "Not contacted", "notes": "", "source": paid}}
    cfg = SimpleNamespace(language="en", compliance=SimpleNamespace(do_not_contact=[]),
                          lists=ListsConfig(areas={"Northshire": "XX-N"},
                                            segments={"glazier": ["craft=glaziery"]}))
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json={"elements": [{"type": "node", "id": 1,
                                 "tags": {"craft": "glaziery", "name": "From The Map"}}]})))
    async with client:
        rows, _ = await L.build_list(cfg, previous=previous, client=client)
    assert sorted(r["name"] for r in rows) == ["From Google", "From The Map"]


def test_one_row_takes_in_one_twin_at_most():
    mine = lambda r: r["source"].startswith("new:")
    old = {"source": "old:1", "name": "Corner Glass", "area": "N", "town": "Northton",
           "phone": "", "email": "", "website": "", "address": ""}
    new = [{**old, "source": f"new:{n}", "phone": f"+00 555 010{n}"} for n in (1, 2)]
    rows, folded = L.fold_duplicates([old, *new], {}, mine)
    assert folded == 1 and [r["source"] for r in rows] == ["old:1", "new:2"]
    assert old["phone"] == "+00 555 0101"


def test_a_shared_host_or_a_name_alone_is_not_the_same_business():
    a = {"name": "Corner Glass", "area": "N", "town": "Northton", "phone": "",
         "website": "https://facebook.com/cornerglass"}
    assert not L._same_business(a, {**a, "name": "Other", "website": "https://facebook.com/other"})
    assert not L._same_business(a, {**a, "town": "", "website": ""})
    chain = {"name": "Big Glass", "area": "N", "phone": "+00 555 0900", "website": ""}
    assert not L._same_business({**chain, "town": "Northton"}, {**chain, "town": "Southton"})
    assert L._same_business({**chain, "town": "Northton"}, {**chain, "town": ""})
    assert L._same_business({**a, "town": "Northton/Nordton"}, {**a, "name": "CORNER GLASS S.L.",
                                                               "town": "Nordton", "website": ""})


@pytest.mark.parametrize("paid", [
    {"areas": {"A": {"circle": "somewhere"}}},
    {"areas": {"A": {"circle": "10,20"}}},
    {"segments": {"g": ["Glass Shop"]}},
    {"segments": {"g": []}},
    {"segments": {"g": [f"c{n}" for n in range(11)]}},
    {"max_per_search": 0},
    {"max_per_search": 1001},
])
def test_config_refuses_what_it_cannot_search_with(paid):
    with pytest.raises(ValidationError):
        ListsConfig(dataforseo=paid)


def test_config_tidies_a_circle_and_a_single_category():
    paid = ListsConfig(dataforseo={"areas": {"A": {"circle": " 10.5, -20.25, 40 ", "postcodes": 3}},
                                   "segments": {"g": "glass_shop"}}).dataforseo
    assert paid.areas["A"].circle == "10.5,-20.25,40" and paid.areas["A"].postcodes == ["3"]
    assert paid.segments == {"g": ["glass_shop"]}
