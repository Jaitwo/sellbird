"""The company register: every company, why it fits, why it wasn't contacted."""

from types import SimpleNamespace

import pytest

from sellbird.register import build_register, company_status, to_csv

CO = {"id": "c1", "name": "Acme Forge", "domain": "acme.example", "industry": "forging company",
      "location": "Springfield", "website": "https://acme.example", "created_at": "2026-01-02 10:00",
      "source": "osm"}


def p(email_status="verified", status="new", first="Nora", title="Managing Director"):
    return {"company_id": "c1", "first_name": first, "last_name": "Vale", "title": title,
            "email": "nora@acme.example", "email_status": email_status, "status": status}


@pytest.mark.parametrize("prospects,outbox,expect", [
    ([p()], [{"status": "sent"}], "Emailed"),
    ([p(status="replied")], [], "Replied"),
    ([p()], [{"status": "approved", "send_at": "2026-01-05T04:00"}], "Approved"),
    ([p()], [{"status": "pending_review"}], "Draft waiting"),
    ([p()], [], "Ready"),
    ([p("risky")], [], "Not contacted"),
    ([p("invalid")], [], "Not contacted"),
    ([p(status="lost")], [], "Not contacted"),
])
def test_status_follows_what_sellbird_did(prospects, outbox, expect):
    assert company_status(CO, prospects, outbox, [], [])[0] == expect


def test_reasons_say_why_nothing_went_out():
    assert "risky" in company_status(CO, [p("risky")], [], [], [])[1]
    assert "no valid email" in company_status(CO, [p("guess")], [], [], [])[1]
    form = [{"signal_code": "CONTACT_FORM_URL", "value_text": "https://acme.example/contact"}]
    why = company_status({**CO, "prospects_checked_at": "x"}, [], [], form, [])[1]
    assert "no named person" in why and "Contact form available" in why
    assert company_status(CO, [], [], [], [])[0] == "Not processed yet"


def test_risky_is_ready_when_you_send_to_risky():
    assert company_status(CO, [p("risky")], [], [], [], send_to_risky=True)[0] == "Ready"
    assert company_status(CO, [p("risky")], [], [], [])[0] == "Not contacted"


def test_an_opt_out_is_not_shown_as_emailed():
    status, why = company_status(CO, [p(status="opted_out")], [{"status": "sent"}], [], [])
    assert status == "Opted out" and "asked not to be emailed" in why


def test_do_not_contact_says_only_what_it_knows():
    assert company_status(CO, [], [], [], ["acme.example"])[1] == "On your do-not-contact list"


@pytest.mark.asyncio
async def test_register_reads_the_live_do_not_contact_list(monkeypatch):
    import sellbird.register as register
    monkeypatch.setattr(register, "live_do_not_contact", lambda config: ["acme.example"])
    from sellbird.config import ComplianceConfig
    config = SimpleNamespace(
        icp=SimpleNamespace(industries=[], titles=[], hiring_signals=[]),
        compliance=ComplianceConfig())

    async def query_db(sql, params=()):
        return [CO] if "FROM companies" in sql else []

    row = (await build_register(query_db, config))[0]
    assert row["status"] == "Excluded" and row["fit"] == 0


@pytest.mark.parametrize("closed", ["rejected", "failed", "cancelled"])
def test_a_queued_contact_whose_drafts_were_stopped_is_not_ready(closed):
    status, why = company_status(CO, [p(status="queued")], [{"status": closed}], [], [])
    assert status == "Not contacted" and "rejected or blocked" in why


def test_write_failed_says_so():
    status, why = company_status(CO, [p(status="write_failed")], [], [], [])
    assert status == "Not contacted" and "draft" in why.lower() and "not relevant" not in why


def test_every_contact_on_the_do_not_contact_list_is_excluded():
    assert company_status(CO, [p()], [], [], ["nora@acme.example"])[0] == "Excluded"
    gmail = {**CO, "domain": ""}
    person = {**p(), "email": "jo@gmail.example"}
    assert company_status(gmail, [person], [], [], ["gmail.example"])[0] == "Excluded"


def test_do_not_contact_is_excluded_first():
    assert company_status(CO, [p()], [{"status": "sent"}], [], ["acme.example"])[0] == "Excluded"


@pytest.mark.asyncio
async def test_register_keeps_companies_without_contacts_and_is_spreadsheet_safe():
    config = SimpleNamespace(
        icp=SimpleNamespace(industries=["forging company"], titles=["Managing Director"], hiring_signals=[]),
        compliance=SimpleNamespace(do_not_contact=[]))
    other = {**CO, "id": "c2", "name": "=HYPERLINK(\"x\")", "domain": "beta.example", "website": ""}

    async def query_db(sql, params=()):
        if "FROM companies" in sql:
            return [CO, other]
        if "FROM prospects" in sql:
            return [p()]
        return []

    rows = await build_register(query_db, config)
    assert [r["company"] for r in rows] == ["Acme Forge", "=HYPERLINK(\"x\")"]  # best fit first
    assert rows[0]["why_selected"].startswith("Found via osm; sector: forging company")
    assert rows[1]["status"] == "Not processed yet" and rows[1]["website"] == "https://beta.example"
    assert "'=HYPERLINK" in to_csv(rows)


@pytest.mark.asyncio
async def test_register_gives_the_phone_to_try_when_no_email_can_be_sent():
    config = SimpleNamespace(
        icp=SimpleNamespace(industries=["forging company"], titles=["Managing Director"], hiring_signals=[]),
        compliance=SimpleNamespace(do_not_contact=[]))
    with_phone = {**CO, "phone": "+1 555 0100", "prospects_checked_at": "2026-01-03 10:00"}
    without = {**CO, "id": "c2", "name": "Beta Forge", "domain": "beta.example", "website": ""}

    async def query_db(sql, params=()):
        if "FROM companies" in sql:
            return [with_phone, without]
        if "FROM prospects" in sql:
            return [p("risky")]
        return []

    rows = {r["company"]: r for r in await build_register(query_db, config)}
    assert "Try phone" in rows["Acme Forge"]["why_not_contacted"]
    assert rows["Acme Forge"]["phone"] == "+1 555 0100"
    assert rows["Beta Forge"]["phone"] == ""  # a company found with no number, or before phones were kept

    import csv
    import io
    [first, second] = csv.DictReader(io.StringIO(to_csv(list(rows.values()))))
    # A number that starts with "+" is written as text, not as a spreadsheet formula.
    assert first["phone"] == "'+1 555 0100" and second["phone"] == ""
    assert list(first)[list(first).index("contact_form") + 1] == "phone"


def test_cli_writes_the_register(tmp_path, monkeypatch, capsys):
    import asyncio
    import sqlite3

    import sellbird.config as sellbird_config
    import sellbird.state as sellbird_state
    from sellbird.cli import cmd_companies
    from sellbird.state import StateManager

    db = tmp_path / "sellbird.db"
    asyncio.run(StateManager(db_path=str(db)).init_db())
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO companies (id, name, domain, industry, location, phone) "
                  "VALUES ('c1', 'Acme Forge', 'acme.example', 'forging company', 'Springfield', "
                  "'555 0100')")
    monkeypatch.setattr(sellbird_state, "DB_PATH", db)
    monkeypatch.setattr(sellbird_config, "load_config", lambda *a, **k: SimpleNamespace(
        icp=SimpleNamespace(industries=["forging company"], titles=[], hiring_signals=[]),
        compliance=SimpleNamespace(do_not_contact=[])))
    out = tmp_path / "register.csv"
    cmd_companies(SimpleNamespace(out=str(out)))
    text = out.read_text(encoding="utf-8-sig")
    assert "Acme Forge" in text and text.startswith("company,website")
    assert "555 0100" in text  # the number discovery stored reaches the file
    assert "1 companies" in capsys.readouterr().out


def test_cli_without_a_database_says_so(tmp_path, monkeypatch, capsys):
    import sellbird.state as sellbird_state
    from sellbird.cli import cmd_companies

    monkeypatch.setattr(sellbird_state, "DB_PATH", tmp_path / "missing.db")
    cmd_companies(SimpleNamespace(out=str(tmp_path / "x.csv")))
    assert "No database yet" in capsys.readouterr().out
    assert not (tmp_path / "x.csv").exists()
