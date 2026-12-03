"""Batch Chatterbox con database, campione e risultati temporanei."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from conftest import inserisci_corso
from studyhub.ai import guided
from studyhub.config import settings
from studyhub.db import session
from studyhub.media import tts, voce_batch
from typer.testing import CliRunner

MPEG_FRAME = b"\xff\xfb\x90\x00" + bytes(413)  # MPEG-1 Layer III, 128 kbit/s, 44,1 kHz
ID3_TAG = b"ID3\x04\x00\x00\x00\x00\x10\x00" + bytes(2048)
MP3 = ID3_TAG + MPEG_FRAME


@pytest.fixture
def batch(ambiente, monkeypatch):
    local = ambiente / "local"
    for module in (guided, tts, voce_batch):
        monkeypatch.setattr(module, "LOCAL_DIR", local)
    monkeypatch.delenv("STUDYHUB_TTS_ENGINE", raising=False)
    monkeypatch.delenv("STUDYHUB_TTS_VOICE", raising=False)
    settings.extra.update(tts_engine="chatterbox", tts_voice="campione")
    directory = local / "voci"
    directory.mkdir(parents=True)
    (directory / "campione.wav").write_bytes(b"wav")
    (directory / "campione.txt").write_text("Frase di riferimento\n", encoding="utf-8")
    with session() as db:
        inserisci_corso(db, nome="Algebra lineare e geometria", stage="corrente")
    return ambiente / "batch"


def _lezione(
    lecture_id=1, course_id=1, *, date="2026-10-01", number=1, db_model="sonnet", **metadata,
):
    folder = f"corso{course_id}/lezione{lecture_id}"
    lesson = f"{folder}/lesson.json"
    path = settings.uni_root / lesson
    data = {"titolo": "**Circuiti**", "perche_conta": "Calcolo della tensione.", "momenti": [],
            "ascolto": "Ripasso", "model": db_model, "provider": "claude", **metadata}
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    with session() as db:
        db.execute(
            "INSERT INTO lectures (id, course_id, title, folder, date, number) VALUES (?, ?, ?, ?, ?, ?)",
            (lecture_id, course_id, f"Lezione {lecture_id}", folder, date, number),
        )
        db.execute(
            "INSERT INTO ai_outputs (kind, target_id, course_id, input_hash, json_path, model) VALUES (?, ?, ?, ?, ?, ?)",
            (guided.KIND, lecture_id, course_id, "h", lesson, db_model),
        )
    return data, path, path.parent / "guidata"


def _audio_preesistente(adir, data, voice, *, extra=None):
    adir.mkdir()
    manifest = dict(extra or {})
    for name, text in guided._audio_items(data):
        (adir / name).write_bytes(MP3)
        manifest[name] = guided._audio_hash(voice, text)
    guided._save_manifest(adir / "voce.json", manifest)
    return manifest


def _risultato(out_dir, name, data=MP3, lecture_id=1):
    path = out_dir / "out" / str(lecture_id) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_export_esclude_guidata_locale_e_clip_high(batch):
    data, _, adir = _lezione(ascolto="Segreto: chiave privata")
    _lezione(2, provider="local")
    _lezione(3, model="qwen-35b")
    _lezione(4, db_model="qwen-35b", provider=None, model=None)

    assert [row["id"] for row in voce_batch.candidates()] == [1]
    result = voce_batch.export_job([1, 2, 3, 4], batch, by="colab-gpu")

    assert result == {"lectures": 1, "items": 1, "job_path": batch / "job.json",
                      "voice_path": batch / "voice.wav", "skipped_lectures": 3}
    assert _json(result["job_path"]) == {
        "version": 1, "voice_id": "chatterbox:campione", "engine": "chatterbox",
        "voice": {"name": "campione", "text": "Frase di riferimento"},
        "items": [{"key": "1/intro.mp3", "lecture_id": 1, "name": "intro.mp3",
                   "text_hash": guided._audio_hash(tts.voice_id(), guided._audio_items(data)[0][1]),
                   "text": "Circuiti. Calcolo della tensione."}],
    }
    assert result["voice_path"].read_bytes() == b"wav"
    assert not adir.exists()
    claim = _json(voce_batch.LOCAL_DIR / "voce_claims.json")["1"]
    assert claim["by"] == "colab-gpu"
    assert datetime.fromisoformat(claim["at"]).utcoffset() == timedelta(0)
    _risultato(batch, "intro.mp3")
    assert voce_batch.import_results(batch)["completed_lectures"] == [1]
    assert voce_batch.claimed_ids() == set()


def test_candidati_priorita_dal_fondo_exclude_e_limite(batch):
    with session() as db:
        inserisci_corso(db, cid=2, nome="Analisi matematica 2", stage="arretrato")
        inserisci_corso(db, cid=3, nome="Elettronica", stage="corrente")
        inserisci_corso(db, cid=4, stage="futuro")
        inserisci_corso(db, cid=5, stage="corrente", active=0)
        inserisci_corso(db, cid=6, stage="corrente", passed=1)
    _lezione(1, number=2)
    _lezione(2, number=2)
    _lezione(3, date="2026-10-02", db_model="codex:default")
    _lezione(4, number=3)
    _lezione(5, 2, date="2026-10-15", db_model="claude-sonnet")
    _lezione(6, 3, date="2026-10-30")
    for course_id in (4, 5, 6):
        _lezione(course_id + 4, course_id)
    data, _, adir = _lezione(11, date="2026-11-01")
    _audio_preesistente(adir, data, tts.voice_id())
    voce_batch.claim([4], by="modal")

    assert [row["id"] for row in voce_batch.candidates()] == [3, 2, 1, 5, 6]
    assert [row["id"] for row in voce_batch.candidates(limit=2, dal_fondo=True, exclude={6})] == [5, 1]


def test_round_trip_preserva_altre_chiavi_e_libera_il_claim(batch):
    data, _, adir = _lezione()
    old_manifest = _audio_preesistente(adir, data, tts.VOICE, extra={"legacy.mp3": "altro-hash"})

    assert voce_batch.export_job([1], batch)["items"] == 2
    assert voce_batch.claimed_ids() == {1}
    assert _json(adir / "voce.json") == old_manifest
    _risultato(batch, "intro.mp3")
    partial = voce_batch.import_results(batch)
    assert partial == {"imported": 1, "skipped_changed": 0, "invalid": 0, "missing": 1, "completed_lectures": []}
    assert voce_batch.claimed_ids() == {1}
    assert _json(adir / "voce.json")["ascolto.mp3"] == old_manifest["ascolto.mp3"]
    _risultato(batch, "ascolto.mp3", MPEG_FRAME)
    final = voce_batch.import_results(batch)

    assert final == {"imported": 2, "skipped_changed": 0, "invalid": 0, "missing": 0, "completed_lectures": [1]}
    assert voce_batch.claimed_ids() == set()
    assert _json(adir / "voce.json") == {
        "legacy.mp3": "altro-hash",
        **{name: guided._audio_hash(tts.voice_id(), text) for name, text in guided._audio_items(data)},
    }
    assert (adir / "intro.mp3").read_bytes() == MP3
    assert not list(adir.glob("*.part"))


@pytest.mark.parametrize("change", ["testo", "voce", "privacy"])
def test_import_salta_clip_cambiata(batch, change):
    data, path, adir = _lezione()
    voce_batch.export_job([1], batch)
    _risultato(batch, "ascolto.mp3")
    if change == "voce":
        settings.extra["tts_voice"] = "altra-voce"
    else:
        data.update({"ascolto": "Testo nuovo"} if change == "testo" else {"provider": "local"})
        path.write_text(json.dumps(data), encoding="utf-8")

    result = voce_batch.import_results(batch)

    assert result == {"imported": 0, "skipped_changed": 1, "invalid": 0, "missing": 1, "completed_lectures": []}
    assert not adir.exists()
    assert voce_batch.claimed_ids() == {1}


def test_import_rifiuta_header_invalido_e_mp3_troppo_corto(batch):
    _, _, adir = _lezione()
    voce_batch.export_job([1], batch)
    _risultato(batch, "intro.mp3", b"audio non MP3" * 100)
    _risultato(batch, "ascolto.mp3", MPEG_FRAME[:-1])

    result = voce_batch.import_results(batch)

    assert result == {"imported": 0, "skipped_changed": 0, "invalid": 2, "missing": 0, "completed_lectures": []}
    assert not adir.exists()
    assert voce_batch.claimed_ids() == {1}


def test_mp3_richiede_un_frame_valido_dopo_id3():
    assert voce_batch.is_valid_mp3(MP3)
    assert voce_batch.is_valid_mp3(MPEG_FRAME)
    assert not voce_batch.is_valid_mp3(ID3_TAG)
    assert not voce_batch.is_valid_mp3(ID3_TAG[:-len(MPEG_FRAME)] + MPEG_FRAME)
    assert not voce_batch.is_valid_mp3(ID3_TAG + b"\xff\xfb\x00\x00" + bytes(1500))


def test_claim_scaduti_e_malformati(batch):
    path = voce_batch.LOCAL_DIR / "voce_claims.json"
    now = datetime.now(timezone.utc)
    valid = {"by": "modal", "at": now.isoformat()}
    expired = {"by": "colab", "at": (now - timedelta(hours=25)).isoformat()}
    path.write_text(json.dumps({"1": expired, "2": valid, "3": {"by": "colab", "at": "?"},
                                "4": None, "errato": valid, "5": {"by": "colab"}}), encoding="utf-8")

    assert voce_batch.claimed_ids() == {2}
    assert voce_batch.claim([2, 1, 1], by="nuovo") == [1]
    assert _json(path)["2"] == valid
    assert set(_json(path)) == {"1", "2"}
    assert voce_batch.release([1, 1, 3]) == 1
    assert voce_batch.release(all_claims=True) == 1
    assert _json(path) == {}
    assert not path.with_suffix(".part").exists()


def test_export_concorrenti_prenotano_la_lezione_una_volta(batch, monkeypatch):
    _lezione()
    ready = Barrier(2, timeout=5)
    original = tts._modal_voice

    def voice(*args):
        ready.wait()
        return original(*args)

    monkeypatch.setattr(tts, "_modal_voice", voice)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda i: voce_batch.export_job([1], batch / str(i)), (1, 2)))

    assert sorted(result["lectures"] for result in results) == [0, 1]
    assert len(list(batch.glob("*/job.json"))) == 1
    assert voce_batch.claimed_ids() == {1}


def test_export_richiede_chatterbox_e_campione_ammesso(batch):
    _lezione()
    settings.extra["tts_engine"] = "edge"
    with pytest.raises(ValueError, match="tts_engine=chatterbox"):
        voce_batch.export_job([1], batch)
    settings.extra["tts_engine"] = "chatterbox"
    (voce_batch.LOCAL_DIR / "voci" / "campione.txt").write_text("Segreto: chiave privata", encoding="utf-8")
    with pytest.raises(ValueError, match="campione vocale sensibile"):
        voce_batch.export_job([1], batch)
    assert not batch.exists()
    assert voce_batch.claimed_ids() == set()


def test_stato_distingue_edge_chatterbox_e_audio_parziale(batch):
    data, _, adir = _lezione()
    _audio_preesistente(adir, data, tts.voice_id())
    data, _, adir = _lezione(2)
    _audio_preesistente(adir, data, tts.VOICE)
    _lezione(3, ascolto="Segreto: chiave privata")
    _lezione(4, provider="local")
    with session() as db:
        inserisci_corso(db, cid=2, nome="Corso senza lezioni", stage="futuro")
        db.execute("INSERT INTO ai_outputs (kind, target_id, input_hash) VALUES ('lecture_notes', 1, 'h')")
    voce_batch.claim([2, 3])

    result = voce_batch.stato()

    assert result["totals"] == {"lezioni": 4, "appunti": 1, "guidata": 4, "guidata_locale": 1,
                                "voce_chatterbox_completa": 1, "voce_da_fare_edge": 1,
                                "voce_mancante_parziale": 1, "clip_da_fare": 3, "claimed": 2}
    assert [course["lezioni"] for course in result["courses"]] == [4, 0]


def test_cli_export_import_stato_e_libera(batch):
    from studyhub.cli import app

    _lezione()
    _lezione(2, date="2026-11-01")
    runner = CliRunner()
    export = runner.invoke(app, ["voce-esporta", "--quante", "1", "--dal-fondo", "--out", str(batch), "--by", "gpu"])
    assert export.exit_code == 0, export.output
    assert "Lezioni esportate: 1" in export.output
    assert voce_batch.claimed_ids() == {1}
    assert _json(voce_batch.LOCAL_DIR / "voce_claims.json")["1"]["by"] == "gpu"
    for name in ("intro.mp3", "ascolto.mp3"):
        _risultato(batch, name)
    imported = runner.invoke(app, ["voce-importa", str(batch)])
    assert imported.exit_code == 0, imported.output
    assert "Clip importate: 2" in imported.output
    assert "Lezioni completate: 1" in imported.output
    state = runner.invoke(app, ["voce-stato"])
    assert state.exit_code == 0, state.output
    assert "Chatterbox" in state.output and "Totale" in state.output
    voce_batch.claim([2])
    empty = runner.invoke(app, ["voce-esporta", "--out", str(batch)])
    assert empty.exit_code == 0, empty.output
    assert "Nessuna lezione candidata" in empty.output
    freed = runner.invoke(app, ["voce-libera", "2"])
    assert freed.exit_code == 0 and "Lezioni liberate: 1" in freed.output
    voce_batch.claim([2])
    freed = runner.invoke(app, ["voce-libera", "--tutte"])
    assert freed.exit_code == 0 and "Lezioni liberate: 1" in freed.output
    assert voce_batch.claimed_ids() == set()


def test_export_pulisce_out_e_results_preesistenti(batch):
    _lezione(2)
    stale = batch / "out" / "2" / "intro.mp3"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(MP3)
    (batch / "results.jsonl").write_text('{"stale": true}\n', encoding="utf-8")

    result = voce_batch.export_job([2], batch)

    assert result["lectures"] == 1
    assert not (batch / "out").exists()
    assert not (batch / "results.jsonl").exists()


def test_cli_export_preserva_il_job_ancora_prenotato(batch):
    from studyhub.cli import app

    _lezione()
    voce_batch.export_job([1], batch)
    job = (batch / "job.json").read_bytes()
    _risultato(batch, "intro.mp3")
    results = batch / "results.jsonl"
    results.write_text('{"done": true}\n', encoding="utf-8")
    runner = CliRunner()
    command = ["voce-esporta", "--out", str(batch)]

    no_candidates = runner.invoke(app, command)
    assert no_candidates.exit_code == 1 and "voce-importa" in no_candidates.output
    _lezione(2)
    with_candidate = runner.invoke(app, command)
    assert with_candidate.exit_code == 1 and "voce-libera" in with_candidate.output
    assert (batch / "job.json").read_bytes() == job
    assert (batch / "out" / "1" / "intro.mp3").read_bytes() == MP3
    assert results.is_file()
    assert voce_batch.claimed_ids() == {1}

    assert voce_batch.release([1]) == 1
    assert voce_batch.export_job([2], batch)["lectures"] == 1
