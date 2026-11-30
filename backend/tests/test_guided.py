"""Lezione guidata: profili didattici, spezzoni dentro la registrazione, testo per la voce."""
from studyhub.ai import guided
from studyhub.media.tts import _pulisci
from studyhub.study.pedagogia import profilo_corso


def test_profilo_per_corso():
    assert profilo_corso("Elettronica analogica e digitale (2026/2027)").chiave == "elettronica"
    assert profilo_corso("Analisi matematica [Matricole pari] (2025/2026)").chiave == "matematica"
    assert profilo_corso("Applicazioni e metodi matematici (2026/2027)").chiave == "matematica"
    assert profilo_corso("Sistemi operativi (2026/2027)").chiave == "sistemi_operativi"
    assert profilo_corso("Metodi statistici per l'ingegneria (2026/2027)").chiave == "statistica"
    assert profilo_corso("Elettromagnetismo e ottica (2026/2027)").chiave == "fisica"
    assert profilo_corso("Visione artificiale (2026/2027)").chiave == "visione"
    assert profilo_corso("Corso sconosciuto").chiave == "base"


def _momento(a, b, corretta=1):
    return {"inizio_s": a, "fine_s": b, "verifica": [
        {"domanda": "?", "opzioni": ["a", "b", "c", "d"], "corretta": corretta, "perche": ""}]}


def test_clean_spezzoni_e_risposte():
    data = {"momenti": [_momento(5000, 5100), _momento(-10, 5, corretta=7), _momento(100, 2000)]}
    out = guided._clean(data, duration=3000)
    starts = [m["inizio_s"] for m in out["momenti"]]
    assert starts == sorted(starts)
    for m in out["momenti"]:
        assert 0 <= m["inizio_s"] < m["fine_s"] <= 3000
        assert m["fine_s"] - m["inizio_s"] <= 420       # mai spezzoni oltre 7 minuti
    primo = out["momenti"][0]                            # quello da -10 s: risposta con indice fuori scala tolta
    assert primo["inizio_s"] == 0 and primo["verifica"] == []


def test_audio_items_coprono_tutto():
    data = {"titolo": "T", "perche_conta": "P", "ascolto": "A", "momenti": [
        {"semplice": "s0", "lavagna": [{"scritto": "x", "detto": "d0"}, {"scritto": "y", "detto": "d1"}]}]}
    names = [n for n, _ in guided._audio_items(data)]
    assert names == ["intro.mp3", "m0_semplice.mp3", "m0_lav0.mp3", "m0_lav1.mp3", "ascolto.mp3"]


def test_voce_senza_markdown_ne_latex():
    assert _pulisci("**Tau** vale $RC$ \\cdot  # titolo") == "Tau vale RC titolo"


class _Res:
    def __init__(self, model):
        self.data, self.model, self.duration_s = {"momenti": []}, model, 1.0


def _finti(monkeypatch, codex_giu=False):
    chiamati = []
    monkeypatch.setattr(guided, "claude_run", lambda *a, **k: chiamati.append("claude") or _Res("sonnet"))

    def codex(*a, **k):
        chiamati.append("codex")
        if codex_giu:
            raise guided.codex_runner.CodexRateLimited("usage limit")
        return _Res("codex:default")

    monkeypatch.setattr(guided.codex_runner, "run", codex)
    monkeypatch.setattr(guided.codex_runner, "available", lambda: True)
    monkeypatch.setattr(guided, "run_json", lambda *a, **k: chiamati.append("local") or _Res("35b"))
    return chiamati


def test_codex_prima_poi_sonnet(monkeypatch):
    chiamati = _finti(monkeypatch, codex_giu=True)
    assert guided._call("filtri passa basso", "codex").provider == "claude"
    assert chiamati == ["codex", "claude"]


def test_solo_codex_non_tocca_la_quota_claude(monkeypatch):
    import pytest
    chiamati = _finti(monkeypatch, codex_giu=True)
    with pytest.raises(guided.codex_runner.CodexRateLimited):
        guided._call("filtri passa basso", "codex", solo=True)
    assert chiamati == ["codex"]


def test_codex_mai_con_dati_sensibili(monkeypatch):
    chiamati = _finti(monkeypatch)
    guided._call("IBAN IT60X0542811101000000123456", "codex")
    assert chiamati == ["local"]
