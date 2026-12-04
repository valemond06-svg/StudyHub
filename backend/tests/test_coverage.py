import hashlib
import json
import os
import shutil
from datetime import date
from pathlib import Path
from unittest.mock import Mock, call

import pymupdf
import pytest
from conftest import inserisci_corso
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from studyhub.cli import app
from studyhub.ingest import indexer, ocr
from studyhub.search import search
from studyhub.study import bank, coverage, demand, workload

TODAY = date(2026, 12, 4)
TAYLOR = "Il polinomio della serie di Taylor usa le derivate. Il resto di Lagrange controlla la convergenza."
WEAK = "Trasformata di Fourier: qui è citato lo spettro. Seguono altre osservazioni."
SUMMARY = "Polinomio, derivate, resto di Lagrange e convergenza."


@pytest.fixture
def notes_pdf(ambiente, monkeypatch):
    cache = ambiente / "ocr"
    cache.mkdir()
    monkeypatch.setattr(ocr, "CACHE", cache)
    transcribe = Mock(side_effect=AssertionError("OCR richiesto a un modello"))
    embed = Mock(side_effect=AssertionError("Embedding richiesto a un modello"))
    monkeypatch.setattr(ocr, "_transcribe", transcribe)
    monkeypatch.setattr(indexer.embed, "iter_embed_blocks", embed)

    def make(filename, *pages, course_id=1, cached=True):
        path = ambiente / "uni" / f"corso{course_id}" / "appunti_personali" / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        with pymupdf.open() as pdf:
            for _ in pages:
                pdf.new_page()
            pdf.save(path)
        if cached:
            _write_cache(path, pages)
        return path

    def _write_cache(path, pages):
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        ocr.cache_path(sha).write_text(json.dumps([
            {"numero": number, "testo": text} for number, text in enumerate(pages, 1)
        ]), encoding="utf-8")

    yield make, _write_cache
    transcribe.assert_not_called()
    embed.assert_not_called()


def _topic(db, tid, name, summary=SUMMARY, *, course_id=1, hidden=0):
    db.execute("INSERT INTO study_topics (id, course_id, name, summary_md, hidden) VALUES (?, ?, ?, ?, ?)",
               (tid, course_id, name, summary, hidden))


def _course(db, cid=1):
    return dict(db.execute("SELECT * FROM courses WHERE id=?", (cid,)).fetchone())


def test_cache_tardiva_indice_ricerca_e_nessuna_unita(db, notes_pdf):
    make, write_cache = notes_pdf
    inserisci_corso(db, stage="corrente")
    path = make("2026-12-04_Lezione_1.pdf", TAYLOR, cached=False)
    db.commit()
    course = _course(db)
    assert indexer.index_course(course)["nuovi"] == 1
    doc = db.execute("SELECT id, n_pages FROM documents").fetchone()
    assert doc["n_pages"] == 1
    assert ocr.pending() == []
    assert db.execute("SELECT count(*) FROM chunks").fetchone()[0] == 0

    write_cache(path, [(TAYLOR + " ") * 20])
    assert indexer.index_course(course)["aggiornati"] == 1
    hits = search("Taylor", [1], semantic=False)["results"]
    assert hits and all(hit["doc_id"] == doc["id"] and hit["page"] == 1 for hit in hits)
    assert {row[0] for row in db.execute("SELECT ocr_source FROM chunks")} == {1}
    assert indexer.embed_pending() == 0
    assert bank.sync_units(1) == {"added": 0, "skipped": []}
    assert db.execute("SELECT count(*) FROM study_units").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM study_items").fetchone()[0] == 0


def test_copertura_prudente_per_pagina_corso_e_ricalcolo_idempotente(db, notes_pdf):
    make, write_cache = notes_pdf
    inserisci_corso(db)
    inserisci_corso(db, 2)
    _topic(db, 1, "Serie di Taylor")
    _topic(db, 2, "Trasformata di Fourier", "spettro armoniche frequenza convoluzione campionamento segnale periodico")
    _topic(db, 3, "Integrali impropri", "convergenza e criterio di confronto")
    _topic(db, 4, "Polinomio di Taylor", hidden=1)
    _topic(db, 5, "Resto di Lagrange", course_id=2)
    path = make("2026-12-04_Integrali_impropri.pdf", WEAK, TAYLOR, "Serie di Taylor")
    db.commit()
    report, errors, changed = coverage.refresh_course(_course(db))
    assert (report, errors, changed) == ({"documenti": 1, "pagine": 3, "argomenti": ["Serie di Taylor"]}, [], True)
    match, = coverage.entries(db, 1)
    assert (match["topic_id"], match["page"], match["score"], match["covered_on"]) == (1, 2, 1.0, "2026-12-04")
    assert db.execute("SELECT COUNT(*) FROM topic_coverage").fetchone()[0] == 1

    old_changes = db.total_changes
    assert coverage.recalculate(db, 1) is False
    assert db.total_changes == old_changes
    write_cache(path, (WEAK, "Serie di Taylor citata di passaggio."))
    assert coverage.refresh_course(_course(db))[2] is True
    assert coverage.entries(db, 1) == []


def test_duplicati_crediti_inclusivi_e_teoria(db, client, notes_pdf):
    make, _ = notes_pdf
    inserisci_corso(db)
    _topic(db, 1, "Serie di Taylor")
    _topic(db, 2, "Integrali impropri", "convergenza e criterio di confronto")
    current = make("2026-12-04_Taylor.pdf", TAYLOR, "Altra pagina.")
    shutil.copyfile(current, current.with_name("2026-12-05_copia.pdf"))
    make("2026-12-03_Taylor.pdf", TAYLOR)
    db.execute("INSERT INTO plan_done VALUES ('esercizi:1:99', '2026-12-04T22:00:00+01:00', 30)")
    db.commit()
    coverage.refresh_course(_course(db))

    result = demand.demand(TODAY, days=7)
    info, = result["workload"]["courses"]
    assert info["appunti"] == {"documenti": 2, "pagine": 3, "argomenti_coperti": 1, "crediti_h": 1.0}
    assert info["crediti_h"] == 1.5
    items = {item["id"] for item in result["items"]}
    assert "teoria:1:1" not in items
    assert {"teoria:1:2", "esercizi:1:1", "esercizi:1:2"} <= items

    db.execute("INSERT INTO course_workload (course_id, cfu, cfu_confirmed, prep_percent, prep_updated_at) VALUES (1, 6, 1, 50, '2026-12-04T21:59:00+01:00')")
    db.commit()
    info, = client.get("/api/plan/workload").json()["courses"]
    assert info["appunti"] == {"documenti": 2, "pagine": 3, "argomenti_coperti": 1, "crediti_h": 0.67}
    assert info["crediti_h"] == 1.17
    assert info["restante_h"] == 55.83

    db.execute("UPDATE course_workload SET prep_updated_at='2026-12-05T10:00:00+01:00'")
    db.commit()
    assert workload.summary(TODAY)["courses"][0]["appunti"]["crediti_h"] == 0.67
    assert len(coverage.entries(db, 1)) == 3  # la copertura rimane per singolo documento


def test_cli_selezione_riepilogo_ed_evento_solo_per_corsi_cambiati(db, notes_pdf, monkeypatch):
    make, _ = notes_pdf
    inserisci_corso(db)
    inserisci_corso(db, 2, "Fisica")
    inserisci_corso(db, 3, "Robotica")
    _topic(db, 1, "Serie di Taylor")
    path = make("2026-12-04_Taylor.pdf", "Altra pagina.", TAYLOR)
    make("2026-12-04_Fisica.pdf", "", course_id=2, cached=False)
    db.commit()
    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    runner = CliRunner()

    selected = runner.invoke(app, ["appunti", "analisi"])
    assert selected.exit_code == 0, selected.output
    assert "Documenti 1 · Pagine 2 · Argomenti coperti 1 (Serie di Taylor)" in selected.output
    assert send.call_args_list == [call("studyhub.carico_aggiornato", {"course_id": 1})]
    all_courses = runner.invoke(app, ["appunti"])
    assert all_courses.exit_code == 0, all_courses.output
    assert "Fisica" in all_courses.output and "Robotica" not in all_courses.output
    assert send.call_args_list[-1:] == [call("studyhub.carico_aggiornato", {"course_id": 2})]
    official = path.parent.parent / "moodle" / "dispensa.txt"
    official.parent.mkdir()
    official.write_text(TAYLOR, encoding="utf-8")
    assert runner.invoke(app, ["appunti"]).exit_code == 0
    assert db.execute("SELECT 1 FROM documents WHERE path='corso1/moodle/dispensa.txt'").fetchone()
    assert send.call_count == 2
    path.unlink()
    path.parent.rmdir()
    assert runner.invoke(app, ["appunti"]).exit_code == 0
    assert send.call_args_list[-1:] == [call("studyhub.carico_aggiornato", {"course_id": 1})]
    assert send.call_count == 3
    assert coverage.entries(db, 1) == []


def test_api_copertura_richiede_token(client, db, notes_pdf):
    from studyhub.api.app import app as api_app

    make, _ = notes_pdf
    inserisci_corso(db)
    _topic(db, 1, "Serie di Taylor")
    make("2026-12-04_Taylor.pdf", TAYLOR)
    db.commit()
    coverage.refresh_course(_course(db))

    url = "/api/courses/1/coverage"
    unauthenticated = TestClient(api_app)
    assert unauthenticated.get(url).status_code == 401
    assert unauthenticated.get(url, headers={"Authorization": "Bearer errato"}).status_code == 401
    row, = client.get(url).json()
    assert row["topic"] == "Serie di Taylor"
    assert row["path"] == "corso1/appunti_personali/2026-12-04_Taylor.pdf"
    assert row["doc_id"] > 0 and row["page"] == 1 and row["score"] == 1.0
    assert client.get("/api/courses/999/coverage").status_code == 404


def test_index_aggiorna_copertura_e_carico_al_cambiare_della_cache(db, notes_pdf):
    make, write_cache = notes_pdf
    inserisci_corso(db)
    _topic(db, 1, "Serie di Taylor")
    path = make("2026-12-04_Taylor.pdf", TAYLOR, WEAK)
    db.commit()
    course = _course(db)
    coverage.refresh_course(course)

    write_cache(path, (WEAK, TAYLOR))
    assert indexer.index_course(course)["aggiornati"] == 1
    match, = coverage.entries(db, 1)
    assert match["page"] == 2
    result = demand.demand(TODAY, days=7)
    assert result["workload"]["courses"][0]["appunti"] == {
        "documenti": 1, "pagine": 2, "argomenti_coperti": 1, "crediti_h": 0.67,
    }
    assert "teoria:1:1" not in {item["id"] for item in result["items"]}

    path.unlink()
    assert indexer.index_course(course)["rimossi"] == 1
    result = demand.demand(TODAY, days=7)
    assert result["workload"]["courses"][0]["appunti"]["crediti_h"] == 0
    assert "teoria:1:1" in {item["id"] for item in result["items"]}


def test_sottocartella_omonima_indicizzata_come_materiale_normale(db, notes_pdf):
    make, _ = notes_pdf
    inserisci_corso(db, stage="corrente")
    personal = make("2026-12-04_Taylor.pdf", TAYLOR)
    root = personal.parent.parent
    nested = root / "libri_e_appunti" / "appunti_personali" / "2026-12-04_Dispensa.pdf"
    nested.parent.mkdir(parents=True)
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(nested)
    db.commit()

    course = _course(db)
    assert indexer.index_course(course)["nuovi"] == 2
    before = db.execute("SELECT id FROM documents WHERE path LIKE '%Dispensa.pdf'").fetchone()[0]
    assert indexer.index_course(course)["rimossi"] == 0
    assert [row["id"] for row in ocr.pending()] == [before]
    assert [row["path"] for row in coverage.documents(db, 1)] == [f"corso1/appunti_personali/{personal.name}"]
    assert bank.sync_units(1)["skipped"] == [{
        "path": f"corso1/libri_e_appunti/appunti_personali/{nested.name}", "motivo": "troppo poco testo",
    }]
    copy = root / "moodle" / nested.name
    copy.parent.mkdir()
    shutil.copyfile(nested, copy)
    assert indexer.index_course(course)["duplicati"] == 1
    assert db.execute("SELECT duplicate_of FROM documents WHERE path LIKE '%/moodle/%'").fetchone()[0] == before


@pytest.mark.parametrize("refresh", [False, True])
def test_hash_ed_estrazione_lasciano_scrivere_unaltra_connessione(db, notes_pdf, monkeypatch, refresh):
    make, _ = notes_pdf
    inserisci_corso(db)
    personal = make("2026-12-04_Taylor.pdf", TAYLOR)
    official = personal.parent.parent / "moodle" / "dispensa.txt"
    official.parent.mkdir()
    official.write_text(TAYLOR, encoding="utf-8")
    db.commit()
    db.execute("PRAGMA busy_timeout = 0")
    calls = []

    def check_write(operation):
        def run(path):
            db.execute("UPDATE courses SET priority=priority+1 WHERE id=1")
            db.commit()
            calls.append((operation.__name__, path))
            return operation(path)

        return run

    monkeypatch.setattr(indexer, "_sha256", check_write(indexer._sha256))
    monkeypatch.setattr(indexer, "extract", check_write(indexer.extract))
    run = coverage.refresh_course if refresh else indexer.index_course
    run(_course(db))

    assert set(calls) == {("_sha256", personal), ("extract", personal), ("_sha256", official), ("extract", official)}
    assert db.execute("SELECT count(*) FROM documents").fetchone()[0] == 2

    calls.clear()
    monkeypatch.setattr(ocr, "cached_pages", check_write(ocr.cached_pages))
    run(_course(db))

    assert [name for name, _ in calls] == ["cached_pages"]


@pytest.mark.parametrize("summary", ["", "Teorema fondamentale del calcolo integrale"])
def test_senza_termini_di_riassunto_la_sola_citazione_non_copre(db, notes_pdf, summary):
    make, _ = notes_pdf
    inserisci_corso(db)
    _topic(db, 1, "Teorema fondamentale del calcolo integrale", summary)
    make("2026-12-04_Calcolo.pdf", "Rivedere il teorema fondamentale del calcolo integrale.")
    db.commit()

    coverage.refresh_course(_course(db))

    assert coverage.entries(db, 1) == []
    assert "teoria:1:1" in {item["id"] for item in demand.demand(TODAY, days=7)["items"]}


def test_taratura_sugli_appunti_del_riferimento(db):
    local_fixture = os.environ.get("STUDYHUB_COVERAGE_REFERENCE")
    if not local_fixture:
        pytest.skip("Il riferimento contiene trascrizioni private e va fornito in locale")
    fixture = Path(local_fixture)
    positive = {
        25713: {921, 26, 27, 25, 1114, 28, 922, 29, 923},
        25706: {1085, 1075, 1086, 888, 1055, 1060, 918, 1059, 1078, 249},
        25782: {954, 955, 956},
        25777: {627, 630, 1028, 1029},
        24271: {689},
        25291: set(),
    }
    negative = {
        25713: {23, 1113, 24},
        25706: {1065, 887, 917, 1047, 253, 1069, 891, 1062, 1081},
        25782: {957, 638, 699, 671},
        25777: {626, 462, 466, 629, 535, 533, 161, 1031, 1032},
        24271: {978, 976, 963, 331},
    }
    found = set()
    data = json.loads(fixture.read_text(encoding="utf-8"))
    assert {int(cid) for cid in data} == positive.keys()
    for cid, expected in positive.items():
        course = data[str(cid)]
        if cid in negative:
            assert {topic["id"] for topic in course["topics"]} == expected | negative[cid]
        inserisci_corso(db, cid)
        for topic in course["topics"]:
            _topic(db, topic["id"], topic["name"], topic["summary_md"], course_id=cid)
        for index, pages in enumerate(course["notes"], 1):
            doc_id = db.execute(
                "INSERT INTO documents (course_id, path, kind, sha256, n_pages) VALUES (?, ?, 'pdf', ?, ?)",
                (cid, f"corso{cid}/appunti_personali/{index}.pdf", f"{cid}-{index}", len(pages)),
            ).lastrowid
            db.executemany(
                "INSERT INTO chunks (doc_id, course_id, page, text) VALUES (?, ?, ?, ?)",
                [(doc_id, cid, page, text) for page, chunks in enumerate(pages, 1) for text in chunks],
            )
        coverage.recalculate(db, cid)
        matches = {entry["topic_id"] for entry in coverage.entries(db, cid)}
        if cid == 25291:
            assert not matches
        found.update(matches)

    reference = set().union(*positive.values())
    tp = len(found & reference)
    precision = tp / len(found) if found else 0
    recall = tp / len(reference)
    print(f"Precisione {precision:.4f} ({tp}/{len(found)}), richiamo {recall:.4f} ({tp}/{len(reference)})")
    assert precision >= 0.85
    assert recall >= 0.6
    assert 24 not in found


def test_prevenzione_dinamica_non_copre_quella_statica(db, notes_pdf):
    make, _ = notes_pdf
    inserisci_corso(db)
    summary = "Allocazione di risorse, richieste e sequenza."
    _topic(db, 1, "Prevenzione statica del deadlock", summary)
    _topic(db, 2, "Prevenzione dinamica del deadlock", summary)
    make("2026-12-04_Stallo.pdf", "Prevenzione dinamica del deadlock: allocazione di risorse, richieste e sequenza.")
    db.commit()
    coverage.refresh_course(_course(db))
    assert {match["topic_id"] for match in coverage.entries(db, 1)} == {2}


def test_riscontri_su_piu_pagine_sinonimi_e_latex(db, notes_pdf):
    make, _ = notes_pdf
    inserisci_corso(db)
    _topic(db, 1, "Stallo, banchiere e stati sicuri", "Risorse disponibili, richieste e sequenza.")
    _topic(db, 2, "Polinomi ortogonali", "Risorse disponibili, richieste e sequenza.")
    make("2026-12-04_Stallo.pdf", "Deadlock: risorse disponibili. $polinomi ortogonali$",
         "Banker: safe, richieste e sequenza.")
    db.commit()

    coverage.refresh_course(_course(db))

    match, = coverage.entries(db, 1)
    assert (match["topic_id"], match["page"], match["source"]) == (1, 2, "auto")


def test_segno_manuale_csrf_ricalcolo_e_carico(client, db, notes_pdf, monkeypatch):
    from studyhub.api.app import app as api_app

    make, write_cache = notes_pdf
    inserisci_corso(db)
    _topic(db, 1, "Serie di Taylor")
    _topic(db, 2, "Integrali impropri", None)
    _topic(db, 3, "Argomento nascosto", hidden=1)
    path = make("2026-12-04_Taylor.pdf", TAYLOR)
    db.commit()
    coverage.refresh_course(_course(db))

    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    url = "/api/topics/2/coverage"
    browser = TestClient(api_app)
    assert browser.put(url).status_code == 401
    browser.cookies.set("api_token", "test-api-token-12345")
    assert browser.put(url).status_code == 403
    assert browser.delete(url).status_code == 403
    assert client.put("/api/topics/3/coverage").status_code == 404
    assert client.delete("/api/topics/99/coverage").status_code == 404
    send.assert_not_called()

    before = demand.demand(TODAY, days=7)
    assert client.put(url).status_code == 204
    assert client.put("/api/topics/1/coverage").status_code == 204
    assert coverage.refresh_course(_course(db))[2] is False
    assert client.get("/api/courses/1/topics/coverage").json() == [
        {"id": 2, "name": "Integrali impropri", "auto": False, "manual": True, "test": False},
        {"id": 1, "name": "Serie di Taylor", "auto": True, "manual": True, "test": False},
    ]
    assert client.delete("/api/topics/1/coverage").status_code == 204
    rows = {entry["topic_id"]: entry for entry in coverage.entries(db, 1)}
    assert rows[1]["source"] == "auto"
    assert (rows[2]["source"], rows[2]["doc_id"], rows[2]["page"]) == ("manual", None, None)

    marked = demand.demand(TODAY, days=7)
    assert "teoria:1:2" in {item["id"] for item in before["items"]}
    assert "teoria:1:2" not in {item["id"] for item in marked["items"]}
    assert [item for item in marked["items"] if item["kind"] == "esercizi"] == [
        item for item in before["items"] if item["kind"] == "esercizi"
    ]
    assert marked["workload"]["courses"][0]["appunti"] == before["workload"]["courses"][0]["appunti"]
    assert client.delete(url).status_code == 204
    restored = demand.demand(TODAY, days=7)
    assert {key: value for key, value in restored.items() if key != "generated_at"} == {
        key: value for key, value in before.items() if key != "generated_at"
    }
    assert send.call_args_list == [call("studyhub.carico_aggiornato", {"course_id": 1})] * 4

    assert client.put(url).status_code == 204
    write_cache(path, ("Serie di Taylor citata di passaggio.",))
    assert coverage.refresh_course(_course(db))[2] is True
    match, = coverage.entries(db, 1)
    assert (match["topic_id"], match["source"]) == (2, "manual")
