import json
from datetime import date
from random import Random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import inserisci_corso
from fastapi.testclient import TestClient

from studyhub.ai.privacy import current_scope
from studyhub.api.app import app
from studyhub.study import diagnostic
from studyhub.study import diagnostic_model as model, session as study_session
from studyhub.study import workload


def _level(p):
    return 2 if p >= 0.8 else 1 if p >= 0.5 else 0


def test_studente_sintetico_stima_e_classificazione():
    chapters = {"A": -2.6, "B": 0.1, "C": 2.8}
    topics = [{"id": i, "weight": 2, "prior": 0, "chapter": chapter}
              for i, chapter in enumerate((chapter for chapter in chapters for _ in range(2)), 1)]
    truth = {t["id"]: chapters[t["chapter"]] + (0.25 if t["id"] % 2 else -0.25) for t in topics}
    questions = [{"id": 100 * t["id"] + i, "difficulty": 1 + i % 3, "group": t["id"]}
                 for t in topics for i in range(45)]
    errors, accuracy, lengths = [], [], set()
    for seed in range(50):
        rng = Random(seed)
        bank = questions[:]
        evidence = []
        while True:
            estimates, chapter_estimates = model.estimate(topics, evidence)
            item = model.select_question(bank, topics, evidence, estimates, chapter_estimates)
            if item is None:
                break
            topic, difficulty = item["group"], item["difficulty"]
            if rng.random() < model.probability(truth[topic], difficulty, 0):
                guess, score = 0.25, 1
            elif rng.random() < 0.75:
                guess, score = 0, 0
            else:
                guess, score = 0.25, int(rng.random() < 0.25)
            assert not evidence or evidence[-1].topic_id != topic
            evidence.append(model.Evidence(topic, difficulty, guess, score))
            bank.remove(item)
        lengths.add(len(evidence))
        seen = {a.topic_id for a in evidence}
        for tid, ability in truth.items():
            target, obtained = model.probability(ability), estimates[tid].probability
            errors.append(abs(target - obtained))
            accuracy.append(tid in seen and _level(target) == _level(obtained))
    print(f"Errore medio {sum(errors) / len(errors):.4f}, classificazione {sum(accuracy) / len(accuracy):.2%}")
    assert max(lengths) == 30 and min(lengths) < 30
    assert sum(errors) / len(errors) < 0.15
    assert sum(accuracy) / len(accuracy) >= 0.75


@pytest.mark.parametrize("exhausted", [False, True])
def test_stop_considera_solo_capitoli_con_domande_rimaste(exhausted):
    topics = [{"id": tid, "chapter": chapter, "weight": 1}
              for tid, chapter in ((1, "Misurato"), (2, "Misurato"), (3, "Incerto"))]
    evidence = [model.Evidence(1 + i % 2, 2, 0.25, 1) for i in range(12)]
    if exhausted:
        evidence[0] = model.Evidence(3, 2, 0.25, 0)
    estimates = {tid: model.TopicEstimate(1, 1, 0.8) for tid in (1, 2, 3)}
    chapters = {"Misurato": model.Readiness(0.8, 0.005, 2), "Incerto": model.Readiness(0.6, 0.04, 1)}
    items = [{"id": 1, "group": 1, "difficulty": 2}]
    uncertain_item = {"id": 2, "group": 3, "difficulty": 2}

    assert model.select_question(items, topics, evidence, estimates, chapters) is None
    assert model.select_question([*items, uncertain_item], topics, evidence, estimates, chapters) is not None
    assert model.select_question(items, topics, evidence[1:], estimates, chapters) == items[0]


@pytest.mark.parametrize(("first", "second"), [
    ("Teorema 1", "Teorema 2"),
    ("Parte I", "Parte II"),
    ("Metodo generale delle equazioni differenziali lineari omogenee 1",
     "Metodo generale delle equazioni differenziali lineari omogenee 2"),
])
def test_titoli_con_indici_diversi_restano_separati(db, first, second):
    inserisci_corso(db)
    db.executemany("INSERT INTO study_topics (id, course_id, name, chapter) VALUES (?, 1, ?, 'Analisi')",
                   [(1, first), (2, second)])

    assert [topic["aliases"] for topic in diagnostic._topics(db, 1)] == [[1], [2]]


def test_domande_con_indizi_o_rimandi_restano_fuori_dal_test(db):
    inserisci_corso(db)
    db.execute("INSERT INTO study_units (id, course_id, kind, ref_id) VALUES (1, 1, 'lezione', 1)")
    db.execute("INSERT INTO study_topics (id, course_id, name, chapter, unit_id) VALUES (1, 1, 'Gauss', 'Campi', 1)")
    lunga = "Perché si sceglie una superficie su cui il campo è costante e parallelo alla normale"
    for prompt, options, correct in (
        ("Domanda equa sul flusso del campo", ["Uno", "Due", "Tre", "Quattro"], 2),
        ("Perché si usa la legge di Gauss?", ["Sempre nullo", "Indipendente", "Al centro", lunga], 3),
        ("Nella dimostrazione a pagina 25, quale passaggio serve?", ["A", "B", "C", "D"], 0),
        ("Secondo le slide del corso, cosa vale?", ["A", "B", "C", "D"], 1),
        ("Il flusso dipende dalla superficie (p. 12)?", None, 0),
        ("Con pagine di 4 KB e paginazione a due livelli, quante voci?", ["512", "1024", "2048", "4096"], 1),
    ):
        db.execute(
            """INSERT INTO study_items (course_id, unit_id, topic_id, kind, difficulty, prompt_md, options, correct,
               answer_md) VALUES (1, 1, 1, ?, 2, ?, ?, ?, '')""",
            ("multipla" if options else "vero_falso", prompt, json.dumps(options), correct),
        )
    closed, _ = diagnostic._items(db, 1, diagnostic._topics(db, 1), [])
    assert [item["prompt_md"][:12] for item in closed] == ["Domanda equa", "Con pagine d"]


def _bank(db, copies=14, written=False):
    inserisci_corso(db, 1, stage="corrente")
    db.execute("INSERT INTO study_units (id, course_id, kind, ref_id) VALUES (1, 1, 'lezione', 1)")
    for tid, name, chapter in (
        (1, "Trasformata di Fourier", "Analisi"),
        (2, "Trasformata di Fourier (FT)", "Analisi"),
        (3, "Residui polari", "Sviluppi"),
        (4, "Convergenza uniforme", "Sviluppi"),
        (5, "Prodotto tensoriale", "Algebra"),
    ):
        db.execute(
            "INSERT INTO study_topics (id, course_id, name, chapter, unit_id) VALUES (?, 1, ?, ?, 1)",
            (tid, name, chapter),
        )
    for tid in (1, 2, 3, 5):
        for index in range(copies):
            db.execute(
                """INSERT INTO study_items (course_id, unit_id, topic_id, kind, difficulty, prompt_md,
                   options, correct, answer_md) VALUES (1, 1, ?, 'multipla', ?, ?, ?, 0, 'Soluzione privata')""",
                (tid, 1 + index % 3, f"Domanda {tid}/{index}", json.dumps(["A", "B", "C", "D"])),
            )
        db.execute(
            """INSERT INTO study_items (course_id, unit_id, topic_id, kind, prompt_md, answer_md)
               VALUES (1, 1, ?, 'esercizio', ?, 'Soluzione privata')""", (tid, f"Esercizio {tid}"),
        )
    if written:
        db.execute("INSERT INTO exams (course_id, date, kind) VALUES (1, '2027-01-15', 'scritto')")
    db.execute("INSERT INTO topic_coverage_manual (topic_id, covered_on) VALUES (4, '2026-12-01')")
    db.commit()


def _start(client):
    response = client.post("/api/diagnostic/1/start")
    assert response.status_code == 200, response.text
    run = response.json()
    rid = run["id"]
    return run, f"/api/diagnostic/{rid}"


def _submit(client, path, run, **body):
    return client.post(path + "/answer", json={
        "item_id": run["question"]["id"], "position": run["position"], **body,
    })


def test_diagnostico_api_ripresa_fsrs_carico_e_conferma(client, db, monkeypatch):
    _bank(db)
    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    browser = TestClient(app)
    assert browser.post("/api/diagnostic/1/start").status_code == 401
    browser.cookies.set("api_token", "test-api-token-12345")
    assert browser.post("/api/diagnostic/1/start").status_code == 403
    run, path = _start(client)
    assert run == _start(client)[0] == client.get(path + "/next").json()
    assert client.post(path + "/finish").status_code == 409
    assert browser.post(path + "/finish").status_code == 403
    assert "correct" not in run["question"] and "answer_md" not in run["question"]
    assert _submit(client, path, run, choice=4).status_code == 400
    assert _submit(client, path, run, unknown=True, confidence=1).json()["score"] == 0
    assert _submit(client, path, run, unknown=True, confidence=1).json()["score"] == 0
    assert _submit(client, path, run, choice=0).status_code == 409

    before = workload.summary(date(2026, 12, 4))
    while (run := client.get(path + "/next").json())["question"]:
        response = _submit(client, path, run, choice=0, confidence=3)
        assert response.status_code == 200, response.text
    assert 12 <= run["closed_answered"] <= 30
    rows = db.execute("SELECT item_id, topic_id, guess FROM diagnostic_answers ORDER BY position").fetchall()
    assert len(rows) == len({row[0] for row in rows}) == run["closed_answered"]
    assert rows[0]["guess"] == 0 and rows[1]["guess"] == 0.25
    assert all(a["topic_id"] != b["topic_id"] for a, b in zip(rows, rows[1:]))
    assert db.execute("SELECT count(*) FROM study_attempts").fetchone()[0] == len(rows)
    assert db.execute("SELECT count(*) FROM study_items WHERE fsrs IS NOT NULL AND due IS NOT NULL").fetchone()[0] == len(rows)

    finished = client.post(path + "/finish").json()
    assert finished == client.post(path + "/finish").json()
    assert finished == _start(client)[0]
    assert send.call_count == 1
    result = finished["result"]
    assert result["total"] == 4 and result["measured"] == 3
    assert result["low"] < result["percent"] < result["high"]
    assert set(row[0] for row in db.execute("SELECT topic_id FROM topic_coverage_test")) == {1, 2, 3, 5}
    assert db.execute("SELECT topic_id FROM topic_coverage_manual").fetchone()[0] == 4
    assert db.execute("SELECT count(*) FROM course_workload").fetchone()[0] == 0
    after = workload.summary(date(2026, 12, 4))
    assert after["courses"][0]["ripartizione"]["esercizi"] < before["courses"][0]["ripartizione"]["esercizi"]

    applied = client.post(path + "/finish", json={"apply_preparation": True}).json()
    assert applied["preparation_applied"]
    assert db.execute("SELECT prep_percent FROM course_workload").fetchone()[0] == result["percent"]
    assert client.post(path + "/finish", json={"apply_preparation": True}).json() == applied
    assert send.call_count == 2
    new = client.post("/api/diagnostic/1/start", json={"restart": True}).json()
    assert new["id"] != run["id"] and new["position"] == 0


def test_nuovo_diagnostico_sostituisce_la_copertura_del_corso(client, db, monkeypatch):
    _bank(db)
    monkeypatch.setattr("studyhub.brain_events.send", Mock())
    inserisci_corso(db, 2)
    db.execute("INSERT INTO study_topics (id, course_id, name) VALUES (6, 2, 'Altro corso')")
    db.execute("INSERT INTO topic_coverage_test VALUES (6, '2026-12-01', 0.9)")
    db.commit()
    run, path = _start(client)
    while run["question"]:
        assert _submit(client, path, run, choice=0).status_code == 200
        run = client.get(path + "/next").json()
    assert client.post(path + "/finish").status_code == 200
    assert {row[0] for row in db.execute("SELECT topic_id FROM topic_coverage_test")} == {1, 2, 3, 5, 6}

    db.execute("UPDATE study_items SET suspended=1 WHERE topic_id IN (1, 2)")
    db.commit()
    run = client.post("/api/diagnostic/1/start", json={"restart": True}).json()
    path = f"/api/diagnostic/{run['id']}"
    while run["question"]:
        assert _submit(client, path, run, choice=0).status_code == 200
        run = client.get(path + "/next").json()
    response = client.post(path + "/finish")
    assert response.status_code == 200

    assert {row[0] for row in db.execute("SELECT topic_id FROM topic_coverage_test")} == {3, 5, 6}
    assert db.execute("SELECT topic_id FROM topic_coverage_manual").fetchone()[0] == 4
    assert response.json()["result"]["measured"] == 2


@pytest.mark.parametrize("archive_all", [False, True])
def test_risultato_esclude_argomenti_archiviati_durante_il_test(client, db, monkeypatch, archive_all):
    _bank(db, copies=1)
    monkeypatch.setattr("studyhub.brain_events.send", Mock())
    run, path = _start(client)
    while run["question"]:
        assert _submit(client, path, run, choice=0).status_code == 200
        run = client.get(path + "/next").json()
    if archive_all:
        db.execute("UPDATE study_topics SET hidden=3")
        expected = {"percent": 0, "low": 0, "high": 0}
    else:
        db.execute("UPDATE study_topics SET hidden=3 WHERE chapter='Sviluppi'")
        topics = [{"id": 1, "chapter": "Analisi", "weight": 2, "prior": 0},
                  {"id": 5, "chapter": "Algebra", "weight": 2, "prior": 0}]
        evidence = [model.Evidence(*row) for row in db.execute(
            "SELECT topic_id, difficulty, guess, score FROM diagnostic_answers WHERE topic_id IN (1, 5)"
        )]
        _, chapters = model.estimate(topics, evidence)
        expected = model.course_readiness(chapters).public()
    db.commit()

    response = client.post(path + "/finish", json={"apply_preparation": True})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert {name: result[name] for name in expected} == expected
    assert result["total"] == result["measured"] == (0 if archive_all else 2)
    assert {chapter["name"] for chapter in result["chapters"]} == (set() if archive_all else {"Analisi", "Algebra"})
    assert db.execute("SELECT prep_percent FROM course_workload").fetchone()[0] == expected["percent"]


def test_esercizi_facoltativi_privati_e_fuori_dalla_stima(client, db, monkeypatch):
    _bank(db, copies=1, written=True)

    def grade_text(*args, **kwargs):
        assert current_scope()["private"] and "exam_answers" in current_scope()["kinds"]
        return SimpleNamespace(data={"punteggio": 0.8, "feedback_md": "Passaggio corretto"})

    def grade_photo(*args, **kwargs):
        result = grade_text()
        result.images_sent = 1
        return result

    monkeypatch.setattr(study_session, "run_json", grade_text)
    monkeypatch.setattr(study_session, "run_json_content", grade_photo)
    monkeypatch.setattr(study_session, "prepare_images", lambda images: ([{"type": "image"}], 0))
    monkeypatch.setattr("studyhub.brain_events.send", Mock())
    run, path = _start(client)
    while run["question"]["kind"] != "esercizio":
        assert _submit(client, path, run, choice=0).status_code == 200
        run = client.get(path + "/next").json()
    assert run["can_finish"]
    assert _submit(client, path, run, images=["http://example.test/risposta.png"]).status_code == 400
    photo = _submit(client, path, run, images=["data:image/png;base64,eA=="])
    assert photo.status_code == 200, photo.text
    run = client.get(path + "/next").json()
    assert _submit(client, path, run, text="Svolgimento").status_code == 200
    run = client.get(path + "/next").json()
    assert run["question"] is None and run["can_finish"]
    result = client.post(path + "/finish").json()["result"]
    assert len(result["exercises"]) == 2 and result["measured"] == 3
    assert db.execute("SELECT count(*) FROM diagnostic_answers WHERE guess IS NULL").fetchone()[0] == 2
    assert db.execute("SELECT answer FROM study_attempts WHERE answer LIKE '[foto:%'").fetchone()[0] == "[foto: 1]"
