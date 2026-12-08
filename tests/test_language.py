"""language: "es": Sellbird writes in Spanish, with a soft opt-out line and
no US postal-address nag.

The Handler already understood Spanish opt-outs and (since the legal-threat
rules) Spanish complaints. What was missing for an operator in Spain was the
other direction: a way to tell the Writer which language to write in, an
opt-out line worded the way a person there would say it, and a footer that
doesn't ask for the postal address CAN-SPAM requires.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from sellbird.config import (
    ComplianceConfig, compliance_notice, language_of, language_rule, load_config,
)
from tests.test_writer_email_rules import RecordingBrain, SEQ, prospect, state, writer  # noqa: F401

SOFT_LINE = "Si prefieres que no te escriba, dímelo sin problema."
EXAMPLE = Path(__file__).resolve().parent.parent / "docs" / "es" / "sellbird.es.yaml"


# ── The opt-out line ──

@pytest.mark.parametrize("line", [
    SOFT_LINE,
    "Si prefiere que no le escribamos más, dígamelo.",
    "Dime si prefieres que no te contacte y no insisto.",
    "Avísame para que no os moleste otra vez.",
])
def test_a_soft_spanish_opt_out_line_is_accepted(line):
    assert ComplianceConfig(opt_out_line=line).opt_out_line == line


@pytest.mark.parametrize("line", [
    "Un saludo y gracias por tu tiempo.",
    "Espero que te escriba pronto alguien del equipo.",
    "No te escribo para venderte nada.",
])
def test_a_spanish_sign_off_is_still_not_an_opt_out_line(line):
    with pytest.raises(ValidationError):
        ComplianceConfig(opt_out_line=line)


# ── The postal address ──

def _cfg(**compliance):
    return SimpleNamespace(
        channels=SimpleNamespace(email=SimpleNamespace(enabled=True)),
        compliance=ComplianceConfig(**compliance))


def test_no_address_nag_when_the_operator_says_it_is_not_required():
    assert "postal_address" in compliance_notice(_cfg())
    assert compliance_notice(_cfg(require_postal_address=False, opt_out_line=SOFT_LINE)) == ""


def test_a_missing_opt_out_line_is_warned_about_without_citing_us_law():
    notice = compliance_notice(_cfg(require_postal_address=False, opt_out_line=""))
    assert "opt_out_line" in notice
    assert "postal" not in notice and "CAN-SPAM" not in notice


# ── The language setting ──

def test_english_adds_nothing_and_an_unknown_language_is_refused():
    assert language_rule(SimpleNamespace()) == ""
    assert language_rule(SimpleNamespace(language="en")) == ""
    assert language_of(SimpleNamespace(language="xx")) == "en"
    assert "Spanish" in language_rule(SimpleNamespace(language="es"))


def test_the_spanish_example_config_loads_and_cannot_send_as_shipped():
    cfg = load_config(str(EXAMPLE))
    assert cfg.language == "es"
    assert cfg.channels.email.enabled is False
    assert cfg.channels.email.require_approval is True
    assert cfg.channels.email.max_daily_sends == 10
    assert cfg.compliance.opt_out_line == SOFT_LINE
    assert cfg.compliance.require_postal_address is False
    assert compliance_notice(cfg) == ""
    assert set(cfg.lists.areas.values()) == {"ES-A", "ES-V", "ES-MU", "ES-AB", "ES-CS"}
    assert list(cfg.lists.segments) == ["cristalería", "reformista", "interiorista"]
    with pytest.raises(ValidationError):
        load_config_with(language="fr")


def load_config_with(**changes):
    import yaml
    from sellbird.config import SellbirdConfig
    data = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    return SellbirdConfig(**{**data, **changes})


# ── The Writer is told ──

def _spanish(w):
    w.config.language = "es"
    return w


@pytest.mark.asyncio
async def test_first_email_prompt_asks_for_spanish_only_when_set(state):
    brain = RecordingBrain({"subject": "hola", "body": "Hola"})
    await writer(brain, state)._write_personal_email(await prospect(state))
    await _spanish(writer(brain, state))._write_personal_email(await prospect(state, "Eva"))
    english, spanish = brain.prompts
    assert "LANGUAGE:" not in english
    assert "LANGUAGE: write the subject and the body in Spanish" in spanish
    # After the rules it restates, before the output format.
    assert spanish.index("LANGUAGE:") < spanish.index("Return ONLY JSON")


@pytest.mark.asyncio
async def test_sequence_prompt_asks_for_spanish_only_when_set(state):
    brain = RecordingBrain(SEQ)
    await writer(brain, state, provider="instantly")._write_sequence([await prospect(state)])
    await _spanish(writer(brain, state, provider="instantly"))._write_sequence(
        [await prospect(state, "Eva")])
    english, spanish = brain.prompts
    assert "LANGUAGE:" not in english
    assert spanish.index("LANGUAGE:") < spanish.index("Return ONLY a JSON array")


# ── Replies in the plural "you" Spain uses for a company ──

@pytest.mark.parametrize("reply", [
    "No me escribáis más.",
    "Dadme de baja, por favor.",
    "Borradme de vuestra lista",
    "Por favor, no nos mandéis más correos",
    "No volváis a escribirme",
    "no nos contacteis",                      # typed without the accent
])
def test_an_opt_out_in_the_vosotros_form_is_caught_by_rule(reply):
    from sellbird.agents.handler import _opt_out_reason
    assert _opt_out_reason(reply, "")


@pytest.mark.parametrize("reply", [
    "No me escribís nunca, ¿va todo bien?",     # news, not a request
    "Si no me escribáis antes del lunes, os llamo yo",
    "Quitadme una duda: ¿hacéis envíos a Albacete?",
    "Dadme de alta en la tarifa de instalador",
])
def test_ordinary_vosotros_sentences_still_go_to_the_model(reply):
    from sellbird.agents.handler import _opt_out_reason
    assert _opt_out_reason(reply, "") is None
