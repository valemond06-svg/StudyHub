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
