"""Trascrizioni delle lezioni: ammesse solo a Claude (abbonamento), mai a Gemini o Modal (decisione del 30/11/2026)."""
import pytest

from studyhub.ai import llm
from studyhub.ai.claude_runner import ClaudeError
from studyhub.ai.privacy import check_external_allowed, scope
from studyhub.config import settings

SCHEMA = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"]}
TESTO = "Oggi vediamo i filtri passa basso del primo ordine e il diagramma di Bode."


def test_trascrizione_solo_a_claude():
    assert check_external_allowed("claude", TESTO, kind="transcript").allowed
    assert not check_external_allowed("gemini", TESTO, kind="transcript").allowed
    assert not check_external_allowed("modal", TESTO, kind="transcript").allowed
    with scope(kind="transcript"):
        assert check_external_allowed("claude", TESTO).allowed
        assert not check_external_allowed("gemini", TESTO).allowed


def test_restano_a_casa_privati_ocr_e_dati_sensibili():
    assert not check_external_allowed("claude", TESTO, kind="transcript", private=True).allowed
    assert not check_external_allowed("claude", "IBAN IT60X0542811101000000123456", kind="transcript").allowed
    assert not check_external_allowed("claude", TESTO, kind="exam_answers").allowed
    with scope(kind="transcript", private=True):
        assert not check_external_allowed("claude", TESTO).allowed


@pytest.fixture
def provider_finti(ambiente, monkeypatch):
    chiamati = []
    monkeypatch.setattr(llm, "_check_local", lambda: True)
    monkeypatch.setattr(llm, "_agy_exe", lambda: "agy")
    monkeypatch.setattr(llm, "_local", lambda *a, **k: chiamati.append("local") or llm.LLMResult({"x": 1}, "local", "q", 0))
    monkeypatch.setattr(llm, "_gemini", lambda *a, **k: chiamati.append("gemini") or llm.LLMResult({"x": 1}, "gemini", "g", 0))

    class _Res:
        data, model, duration_s = {"x": 1}, "sonnet", 0.1

    def finto_claude(*a, **k):
        chiamati.append("claude")
        if settings.extra.get("_claude_giu"):
            raise ClaudeError("finestra piena")
        return _Res()

    monkeypatch.setattr(llm, "claude_run", finto_claude)
    yield chiamati
    settings.extra.pop("_claude_giu", None)


def test_auto_manda_le_trascrizioni_a_sonnet_prima_del_35b(provider_finti):
    settings.extra["ai_provider"] = "auto"
    assert llm.run_json("sys", TESTO, SCHEMA, kind="transcript").provider == "claude"
    assert provider_finti == ["claude"]


def test_se_claude_non_risponde_ripiega_sul_locale_mai_su_gemini(provider_finti):
    settings.extra.update(ai_provider="auto", _claude_giu=True)
    assert llm.run_json("sys", TESTO, SCHEMA, kind="transcript").provider == "local"
    assert provider_finti == ["claude", "local"]


def test_preferenza_locale_rispettata(provider_finti):
    settings.extra["ai_provider"] = "local"
    assert llm.run_json("sys", TESTO, SCHEMA, kind="transcript").provider == "local"
    assert provider_finti == ["local"]


def test_codex_stesse_regole_di_claude():
    assert check_external_allowed("codex", TESTO, kind="transcript").allowed
    assert not check_external_allowed("codex", TESTO, kind="transcript", private=True).allowed
    assert not check_external_allowed("codex", TESTO, kind="exam_answers").allowed
