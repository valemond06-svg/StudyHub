"""Lezione guidata: profili didattici, spezzoni dentro la registrazione, testo per la voce."""
import hashlib
import json
import sys
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import inserisci_corso
from studyhub.ai import guided
from studyhub.config import settings
from studyhub.db import session
from studyhub.media import tts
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
    chiamati = _finti(monkeypatch, codex_giu=True)
    with pytest.raises(guided.codex_runner.CodexRateLimited):
        guided._call("filtri passa basso", "codex", solo=True)
    assert chiamati == ["codex"]


def test_codex_mai_con_dati_sensibili(monkeypatch):
    chiamati = _finti(monkeypatch)
    guided._call("IBAN IT60X0542811101000000123456", "codex")
    assert chiamati == ["local"]


@pytest.fixture
def config_voce(monkeypatch, tmp_path):
    monkeypatch.delenv("STUDYHUB_TTS_ENGINE", raising=False)
    monkeypatch.delenv("STUDYHUB_TTS_VOICE", raising=False)
    monkeypatch.setattr(settings, "extra", {})
    monkeypatch.setattr(guided, "LOCAL_DIR", tmp_path)
    monkeypatch.setattr(tts, "LOCAL_DIR", tmp_path)
    monkeypatch.setitem(sys.modules, "modal", None)


def _crea_lezione(lid=1, cid=1, kind=guided.KIND, *, db_model="sonnet", **metadata):
    folder = f"corso{cid}/lezione{lid}"
    data = {"titolo": "**Circuiti**", "perche_conta": "Calcolo della tensione.", "momenti": [], "ascolto": "Ripasso",
            "model": db_model, "provider": "claude", **metadata}
    lesson = f"{folder}/lesson.json"
    path = settings.uni_root / lesson
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    with session() as db:
        db.execute("INSERT INTO lectures (id, course_id, title, folder) VALUES (?, ?, ?, ?)",
                   (lid, cid, f"Lezione {lid}", folder))
        db.execute(
            "INSERT INTO ai_outputs (kind, target_id, course_id, input_hash, json_path, model) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, lid, cid, "h", lesson, db_model),
        )
    return data, path.parent / "guidata"


@pytest.fixture
def lezione_guidata(ambiente, config_voce):
    with session() as db:
        inserisci_corso(db)
    return _crea_lezione()


def _modal_finto(monkeypatch, remote):
    narrate = SimpleNamespace(remote=remote)
    lookup = Mock(return_value=lambda: SimpleNamespace(narrate=narrate))
    monkeypatch.setitem(sys.modules, "modal", SimpleNamespace(Cls=SimpleNamespace(from_name=lookup)))
    return lookup


def _clip_modal(items, voice):
    return [{"name": item["name"], "mp3": b"modal", "seconds": 2.0, "elapsed_s": 1.0} for item in reversed(items)]


def _scrivi_edge(text, dest):
    dest.write_bytes(b"edge")
    return dest


def _hash_voce(voice, text):
    return hashlib.sha256(f"{voice}\x00{text}".encode()).hexdigest()[:16]


def test_edge_compatibile_con_manifest_esistente(lezione_guidata, monkeypatch):
    data, adir = lezione_guidata
    adir.mkdir()
    intro, ascolto = guided._audio_items(data)
    manifest = {name: _hash_voce(tts.VOICE, text) for name, text in (intro, ascolto)}
    manifest_path = adir / "voce.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (adir / intro[0]).write_bytes(b"vecchio")

    calls = []

    async def save(text, dest, voice, rate):
        calls.append((text, voice, rate))
        dest.write_bytes(b"edge")

    monkeypatch.setattr(tts, "_save", save)
    assert tts.voice_id() == tts.VOICE
    assert guided.narra(1) == {name: f"guidata/{name}" for name in manifest}
    assert (adir / intro[0]).read_bytes() == b"vecchio"
    assert (adir / ascolto[0]).read_bytes() == b"edge"
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest
    guided.narra(1)
    assert calls == [(ascolto[1], tts.VOICE, tts.RATE)]


def test_modal_aggiorna_manifest_al_cambio_motore_e_testo(lezione_guidata, monkeypatch):
    data, adir = lezione_guidata
    edge = Mock(side_effect=_scrivi_edge)
    monkeypatch.setattr(tts, "synthesize", edge)
    urls = guided.narra(1)
    edge.reset_mock()

    settings.extra.update(tts_engine="kokoro", tts_voice="im_nicola")
    remote = Mock(side_effect=_clip_modal)
    lookup = _modal_finto(monkeypatch, remote)
    assert guided.narra(1) == urls
    lookup.assert_called_once_with("studyhub-tts", "Kokoro")
    remote.assert_called_once_with([
        {"name": "intro.mp3", "text": "Circuiti. Calcolo della tensione."},
        {"name": "ascolto.mp3", "text": "Ripasso"},
    ], {"id": "im_nicola"})
    assert all((adir / name).read_bytes() == b"modal" for name in urls)
    assert not list(adir.glob("*.part"))
    assert json.loads((adir / "voce.json").read_text(encoding="utf-8")) == {
        name: _hash_voce("kokoro:im_nicola", text) for name, text in guided._audio_items(data)
    }

    remote.reset_mock()
    guided.narra(1)
    remote.assert_not_called()
    data["ascolto"] = "Nuovo ripasso"
    (adir.parent / "lesson.json").write_text(json.dumps(data), encoding="utf-8")
    guided.narra(1)
    remote.assert_called_once_with([{"name": "ascolto.mp3", "text": "Nuovo ripasso"}], {"id": "im_nicola"})
    edge.assert_not_called()


def test_cambio_voce_conserva_clip_edge_fino_alla_sintesi_modal(lezione_guidata, monkeypatch):
    data, adir = lezione_guidata
    items = guided._audio_items(data)
    monkeypatch.setattr(tts, "synthesize", _scrivi_edge)
    urls = {name: f"guidata/{name}" for name, _ in items}
    assert guided.narra(1) == urls
    manifest_path = adir / "voce.json"
    manifest_edge = {name: _hash_voce(tts.VOICE, text) for name, text in items}
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest_edge

    settings.extra.update(tts_engine="kokoro", tts_voice="im_nicola")
    remote = Mock(side_effect=ConnectionError)
    _modal_finto(monkeypatch, remote)
    edge = Mock(side_effect=RuntimeError)
    monkeypatch.setattr(tts, "synthesize", edge)

    assert guided.narra(1) == urls
    remote.assert_called_once()
    assert edge.call_count == len(items)
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest_edge
    assert all((adir / name).read_bytes() == b"edge" for name in urls)

    remote.side_effect = _clip_modal
    assert guided.narra(1) == urls
    assert all((adir / name).read_bytes() == b"modal" for name in urls)
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == {
        name: _hash_voce("kokoro:im_nicola", text) for name, text in items
    }


@pytest.mark.parametrize(("engine", "cls"), [("chatterbox", "Chatterbox"), ("qwen3", "Qwen3")])
def test_modal_suddivide_i_batch_e_carica_il_campione(engine, cls, config_voce, tmp_path, monkeypatch):
    directory = tmp_path / "voci"
    directory.mkdir()
    (directory / "campione.wav").write_bytes(b"wav")
    (directory / "campione.txt").write_text("Frase di riferimento\n", encoding="utf-8")
    settings.extra.update(tts_engine=engine, tts_voice="campione")

    remote = Mock(side_effect=_clip_modal)
    lookup = _modal_finto(monkeypatch, remote)
    items = [(f"{i}.mp3", "**Formule**") for i in range(41)]
    out = tts.synthesize_many(items, tmp_path / "audio")
    lookup.assert_called_once_with("studyhub-tts", cls)
    assert sorted(len(call.args[0]) for call in remote.call_args_list) == [5, 6, 6, 6, 6, 6, 6]
    assert all(call.args[1] == {"wav": b"wav", "text": "Frase di riferimento"} for call in remote.call_args_list)
    assert set(out) == {name for name, _ in items}


def test_modal_esegue_quattro_batch_in_parallelo_e_isola_il_fallimento(config_voce, tmp_path, monkeypatch):
    settings.extra["tts_engine"] = "kokoro"
    items = [(f"{i}.mp3", "Circuiti " * (25 - i)) for i in range(25)]
    insieme = Barrier(4, timeout=5)

    def narrate(batch, voice):
        primo = batch[0]["name"]
        if primo in {"0.mp3", "1.mp3", "2.mp3", "3.mp3"}:
            insieme.wait()
        if primo == "0.mp3":
            raise ConnectionError
        return _clip_modal(batch, voice)

    remote = Mock(side_effect=narrate)
    _modal_finto(monkeypatch, remote)
    edge = Mock(side_effect=_scrivi_edge)
    monkeypatch.setattr(tts, "synthesize", edge)
    falliti = set()

    paths = tts.synthesize_many(items, tmp_path, edge_fallbacks=falliti)

    assert remote.call_count == 5
    assert falliti == {f"{i}.mp3" for i in range(0, 25, 5)}
    assert edge.call_count == len(falliti)
    assert {name: path.read_bytes() for name, path in paths.items()} == {
        name: b"edge" if name in falliti else b"modal" for name, _ in items
    }


@pytest.mark.parametrize("batch_fallito", [False, True])
def test_errore_modal_ripiega_su_edge(batch_fallito, config_voce, tmp_path, monkeypatch, caplog):
    settings.extra["tts_engine"] = "kokoro"
    remote = Mock(side_effect=ConnectionError) if batch_fallito else Mock(return_value=[
        {"name": "ok.mp3", "mp3": b"modal"}, {"name": "ko.mp3", "error": "Errore di sintesi"},
    ])
    _modal_finto(monkeypatch, remote)
    edge = Mock(side_effect=_scrivi_edge)
    monkeypatch.setattr(tts, "synthesize", edge)
    paths = tts.synthesize_many([("ok.mp3", "Circuiti"), ("ko.mp3", "Tensione")], tmp_path)
    assert paths["ok.mp3"].read_bytes() == (b"edge" if batch_fallito else b"modal")
    assert paths["ko.mp3"].read_bytes() == b"edge"
    assert edge.call_count == (2 if batch_fallito else 1)
    assert "uso Edge" in caplog.text


def test_manifest_riprova_su_modal_solo_la_clip_di_ripiego(lezione_guidata, monkeypatch):
    data, adir = lezione_guidata
    settings.extra["tts_engine"] = "kokoro"
    remote = Mock(return_value=[
        {"name": "intro.mp3", "mp3": b"modal"}, {"name": "ascolto.mp3", "error": "Errore di sintesi"},
    ])
    _modal_finto(monkeypatch, remote)
    edge = Mock(side_effect=_scrivi_edge)
    monkeypatch.setattr(tts, "synthesize", edge)
    manifest_path = adir / "voce.json"
    intro, ascolto = guided._audio_items(data)

    urls = guided.narra(1)
    assert set(urls) == {intro[0], ascolto[0]}
    edge.assert_called_once_with(ascolto[1], adir / ascolto[0])
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == {
        intro[0]: _hash_voce(tts.voice_id(), intro[1]),
        ascolto[0]: _hash_voce(tts.VOICE, ascolto[1]),
    }

    remote.reset_mock()
    remote.side_effect = _clip_modal
    assert guided.narra(1) == urls
    remote.assert_called_once_with([{"name": ascolto[0], "text": ascolto[1]}], {"id": "if_sara"})
    assert (adir / ascolto[0]).read_bytes() == b"modal"
    assert json.loads(manifest_path.read_text(encoding="utf-8")) == {
        name: _hash_voce(tts.voice_id(), text) for name, text in (intro, ascolto)
    }
    assert edge.call_count == 1


@pytest.mark.parametrize("engine", ["edge", "kokoro"])
def test_clip_high_esclusa_da_tutti_i_provider(engine, config_voce, tmp_path, monkeypatch, caplog):
    settings.extra["tts_engine"] = engine
    remote = Mock(side_effect=ConnectionError)
    _modal_finto(monkeypatch, remote)
    edge = Mock(side_effect=_scrivi_edge)
    monkeypatch.setattr(tts, "synthesize", edge)
    paths = tts.synthesize_many([("alta.mp3", "Segreto: chiave privata"), ("ok.mp3", "Circuiti")], tmp_path)
    if engine == "kokoro":
        remote.assert_called_once_with([{"name": "ok.mp3", "text": "Circuiti"}], {"id": "if_sara"})
    else:
        remote.assert_not_called()
    edge.assert_called_once_with("Circuiti", tmp_path / "ok.mp3")
    assert set(paths) == {"ok.mp3"}
    assert not (tmp_path / "alta.mp3").exists()
    assert "alta.mp3 saltata" in caplog.text
    assert "chiave privata" not in caplog.text


@pytest.mark.parametrize("engine", ["edge", "kokoro"])
@pytest.mark.parametrize(("db_model", "metadata"), [
    ("sonnet", {"provider": "local"}),
    ("qwen-35b", {"provider": None, "model": None}),
    ("codex:default", {"model": "qwen-35b"}),
])
def test_narra_salta_lezione_locale(engine, db_model, metadata, lezione_guidata, monkeypatch, caplog):
    _, adir = _crea_lezione(2, db_model=db_model, **metadata)
    settings.extra["tts_engine"] = engine
    remote = Mock()
    lookup = _modal_finto(monkeypatch, remote)
    edge = Mock()
    monkeypatch.setattr(tts, "synthesize", edge)
    with caplog.at_level("INFO", logger=guided.__name__):
        assert guided.narra(2) is None
    assert "voce locale non ancora disponibile" in caplog.text
    assert not adir.exists()
    lookup.assert_not_called()
    remote.assert_not_called()
    edge.assert_not_called()


def test_cli_voce_tutte_filtra_e_forza(lezione_guidata, monkeypatch):
    from studyhub.cli import app
    from typer.testing import CliRunner

    with session() as db:
        inserisci_corso(db, cid=2)
    _crea_lezione(2, kind="lecture_notes")
    _crea_lezione(3)
    _crea_lezione(4, cid=2)
    narra = Mock(return_value={"intro.mp3": "guidata/intro.mp3", "ascolto.mp3": "guidata/ascolto.mp3"})
    monkeypatch.setattr(guided, "narra", narra)
    monkeypatch.setattr("studyhub.media.ff.probe", lambda path: {"duration": 2.25})
    result = CliRunner().invoke(app, ["voce-tutte", "--corso", "1", "--limite", "1"])
    assert result.exit_code == 0, result.output
    assert "[1/1] Lezione 1" in result.output
    assert "4.5 s di audio" in result.output
    narra.assert_called_once_with(1, force=True)


def test_cli_voce_tutte_conta_le_lezioni_locali(lezione_guidata, monkeypatch):
    from studyhub.cli import app
    from typer.testing import CliRunner

    _, locale = _crea_lezione(2, provider="local")
    _, legacy = _crea_lezione(3, db_model="qwen-35b", provider=None, model=None)
    edge = Mock(side_effect=_scrivi_edge)
    monkeypatch.setattr(tts, "synthesize", edge)
    monkeypatch.setattr("studyhub.media.ff.probe", lambda path: {"duration": 1.0})
    result = CliRunner().invoke(app, ["voce-tutte"])
    assert result.exit_code == 0, result.output
    assert "2 clip · 2.0 s di audio" in result.output
    assert "Lezioni saltate per privacy: 2" in result.output
    assert edge.call_count == 2
    assert not locale.exists() and not legacy.exists()


def test_cli_interrotta_lascia_manifest_coerente(lezione_guidata, monkeypatch):
    from studyhub.cli import app
    from typer.testing import CliRunner

    _, first = lezione_guidata
    _, second = _crea_lezione(2)
    monkeypatch.setattr(tts, "synthesize", _scrivi_edge)
    guided.narra(2)
    write = tts.synthesize_many

    def interrompi(items, dest, **kwargs):
        if dest == second:
            (dest / "intro.mp3").write_bytes(b"prima del Ctrl+C")
            raise KeyboardInterrupt
        return write(items, dest, **kwargs)

    monkeypatch.setattr(tts, "synthesize_many", interrompi)
    monkeypatch.setattr("studyhub.media.ff.probe", lambda path: {"duration": 1.0})
    result = CliRunner().invoke(app, ["voce-tutte"])
    assert result.exit_code == 130
    assert "Rigenerazione interrotta" in result.output
    assert len(json.loads((first / "voce.json").read_text(encoding="utf-8"))) == 2
    assert json.loads((second / "voce.json").read_text(encoding="utf-8")) == {}
    assert guided.get(2)["audio"] == {}
