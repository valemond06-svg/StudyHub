import json
from collections import Counter
from datetime import date, timedelta
from unittest.mock import Mock, call

import pytest
from conftest import inserisci_corso

from studyhub.db import MIGRATIONS, _migrate
from studyhub.study import demand, workload

TODAY = date(2026, 12, 3)


def _lesson(db, cid, lid, offset, duration=3600):
    db.execute(
        "INSERT INTO lectures (id, course_id, title, folder, date, duration) VALUES (?, ?, ?, 'l', ?, ?)",
        (lid, cid, f"Lezione {lid}", (TODAY + timedelta(days=offset)).isoformat(), duration),
    )


def _guided(db, ambiente, cid, lid, duration, offset=0):
    _lesson(db, cid, lid, offset, duration)
    filename = f"guidata-{lid}.json"
    (ambiente / "uni" / filename).write_text(json.dumps({
        "titolo": f"Guidata {lid}", "momenti": [{"inizio_s": 0, "fine_s": 3600, "quaderno": {"minuti": 20}}],
    }), encoding="utf-8")
    db.execute(
        "INSERT INTO ai_outputs (kind, target_id, course_id, input_hash, json_path) VALUES ('guided_lesson', ?, ?, 'h', ?)",
        (lid, cid, filename),
    )


def _declare(db, cid, cfu, prep, at=None, session_cfu=None, until=None):
    db.execute(
        """INSERT INTO course_workload (course_id, cfu, cfu_confirmed, prep_percent, prep_updated_at, session_cfu,
                                        session_cfu_until)
           VALUES (?, ?, 1, ?, ?, ?, ?)""", (cid, cfu, prep, at, session_cfu, until))


def _topic(db, cid, tid, *, lid=None, weight=2, chapter=None, unit=None):
    db.execute(
        """INSERT INTO study_topics (id, course_id, name, lecture_id, weight, chapter, unit_id)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (tid, cid, f"Tema {tid}", lid, weight, chapter, unit),
    )


def test_budget_predefiniti_preparazione_e_minimo(db):
    inserisci_corso(db, 21965, stage="arretrato")
    inserisci_corso(db, 25706, stage="corrente")
    inserisci_corso(db, 25291, stage="corrente")
    inserisci_corso(db, 10, stage="corrente")
    inserisci_corso(db, 11, active=0)
    inserisci_corso(db, 12, passed=1)
    inserisci_corso(db, -509770394, nome="Progetti", stage="archivio")  # cartella locale senza esame
    for lid, offset in enumerate((-2, 0, 3, 5), start=1):
        _lesson(db, 25706, lid, offset)
    _declare(db, 10, 4, 100)
    db.commit()

    result = workload.summary(TODAY)
    rows = {r["course_id"]: r for r in result["courses"]}
    assert set(rows) == {21965, 25706, 25291, 10}
    assert (rows[21965]["cfu"], rows[21965]["budget_h"], rows[21965]["prep"]) == (9, 171, 35)
    assert (rows[25706]["cfu"], rows[25706]["budget_h"], rows[25706]["prep"]) == (12, 228, 27.5)
    assert rows[25291]["cfu"] == 6 and rows[25291]["cfu_confermati"] is True
    assert rows[25291]["prep"] == 15 and rows[25291]["prep_dichiarata"] is False
    assert rows[10]["restante_h"] == 8 and rows[10]["prep_dichiarata"] is True
    assert result["total_h"] == pytest.approx(sum(row["restante_h"] for row in rows.values()), abs=0.01)


def test_crediti_dopo_dichiarazione_senza_doppioni(db):
    inserisci_corso(db)
    inserisci_corso(db, 2)
    _lesson(db, 1, 50, -1)
    _declare(db, 1, 6, 50, "2026-12-01T10:00:00+01:00")
    recent, old = "2026-12-01T09:30:00+00:00", "2026-12-01T08:30:00+00:00"
    block = "esercizi:1:17:2"
    db.executemany("INSERT INTO plan_done VALUES (?, ?, ?)", [
        (block, recent, 30), ("guidata:50", recent, 20), ("teoria:1:3", old, 60), ("guidata:99", recent, 60),
        ("esercizi:2:cap-test", recent, 25), ("ripasso:1:2026-12-01", recent, None),
        ("esercizi:1:18", recent, 2),
    ])
    db.executemany(
        """INSERT INTO study_sessions (course_id, started_at, ended_at, minutes, queue, status, block_id)
           VALUES (1, ?, ?, ?, '[]', ?, ?)""",
        [(recent, recent, 25, "completata", block), (recent, recent, 15, "completata", None),
         (old, old, 60, "completata", None), (recent, None, 60, "aperta", None),
         (recent, recent, 60, "abbandonata", None)],
    )
    db.executemany(
        """INSERT INTO focus_sessions (course_id, started_at, ends_at, stopped_at, planned_seconds, actual_seconds,
                                        kind, block_id)
           VALUES (1, ?, ?, ?, 3600, ?, ?, ?)""",
        [(recent, recent, recent, 1200, "focus", block), (recent, recent, recent, 600, "focus", None),
         (recent, recent, recent, 95, "focus", "esercizi:1:18"), (recent, recent, recent, 600, "pausa", None)],
    )
    db.commit()

    first, second = workload.summary(TODAY)["courses"]
    assert first["crediti_h"] == round((30 + 20 + 15 + 10 + 95 / 60) / 60, 2)
    assert first["restante_h"] == round(57 - (30 + 20 + 15 + 10 + 95 / 60) / 60, 2)
    assert second["crediti_h"] == 0.42


def test_ripartizione_sconti_guidate_copertura_e_simulazioni(db, ambiente):
    inserisci_corso(db, stage="corrente")
    inserisci_corso(db, 2, stage="arretrato")
    _guided(db, ambiente, 1, 10, 3600)
    _guided(db, ambiente, 1, 11, 3600, offset=1)
    _guided(db, ambiente, 2, 20, 3600)
    _topic(db, 1, 101, lid=10)
    _topic(db, 1, 102, lid=11)
    _topic(db, 1, 103)
    _declare(db, 1, 6, 100)
    db.executemany("INSERT INTO exams (id, course_id, date, kind) VALUES (?, ?, ?, ?)",
                   [(7, 1, "2026-12-12", "orale"), (8, 1, "2027-01-08", "scritto")])
    db.commit()

    result = demand.demand(TODAY, 70)
    items = {i["id"]: i for i in result["items"]}
    assert result["workload"] == workload.summary(TODAY) == demand.demand(TODAY, 1)["workload"]
    assert items["guidata:10"]["minutes"] == 30
    assert items["guidata:11"]["minutes"] == 80
    assert items["guidata:20"]["minutes"] == 35
    assert not any(key.startswith(("teoria:1:101", "teoria:1:102")) for key in items)
    assert "teoria:1:103" in items
    assert "esercizi:1:101" in items
    minutes = Counter()
    for item in items.values():
        assert item["minutes"] % 5 == 0 and item["minutes"] <= 90
        if item["course_id"] == 1:
            minutes[item["kind"]] += item["minutes"]
    assert minutes["simulazione"] == 180
    assert minutes["guidata"] + minutes["teoria"] == 215
    assert minutes["esercizi"] == 325
    for exam, duration, day in [(7, 30, "2026-12-12"), (8, 60, "2027-01-08")]:
        parts = [item for key, item in items.items() if key.startswith(f"simulazione:1:{exam}")]
        assert [(part["minutes"], part["min_block"], part["exam_date"]) for part in parts] == [(duration, duration, day)] * 2
    assert len([item for item in items.values() if item["kind"] == "simulazione" and item["course_id"] == 2]) == 3


def test_guidate_priorita_e_capitoli_con_id_stabili(db, ambiente):
    inserisci_corso(db, stage="corrente")
    _declare(db, 1, 1, 100)
    _guided(db, ambiente, 1, 1, 3600)
    _guided(db, ambiente, 1, 2, 3600)
    _topic(db, 1, 1, lid=1, weight=1)
    _topic(db, 1, 2, lid=2, weight=3)
    inserisci_corso(db, 2, stage="corrente")
    _declare(db, 2, 2, 100)
    for tid, chapter in enumerate(["Énergie"] * 9 + ["Circuiti"] * 9, start=10):
        _topic(db, 2, tid, chapter=chapter)
    db.execute("INSERT INTO exams (id, course_id, date, kind) VALUES (9, 1, '2026-12-10', 'orale')")
    db.commit()

    result = demand.demand(TODAY, 70)
    items = {i["id"]: i for i in result["items"]}
    assert items["guidata:2"]["minutes"] == 25
    assert "guidata:1" not in items
    assert items["esercizi:2:cap-energie"]["title"] == "Esercizi · Énergie"
    assert items["esercizi:2:cap-energie"]["minutes"] == 35
    assert items["esercizi:2:cap-circuiti"]["minutes"] == 35
    assert items.keys() == {i["id"] for i in demand.demand(TODAY + timedelta(days=1), 70)["items"]}
    db.execute("INSERT INTO plan_done VALUES ('esercizi:2:cap-energie', '2026-12-04T00:00:00', 45)")
    db.commit()
    assert "esercizi:2:cap-energie" not in {i["id"] for i in demand.demand(TODAY, 70)["items"]}


def test_completamento_parti_ridistribuisce_i_minuti_sugli_id_originali(db):
    inserisci_corso(db)
    _declare(db, 1, 6, 100)
    for tid, weight in [(17, 4), (18, 1), (19, 1), (20, 1), (21, 1)]:
        _topic(db, 1, tid, weight=weight)
    db.commit()

    def exercises():
        return {i["id"]: i["minutes"] for i in demand.demand(TODAY, 1)["items"] if i["kind"] == "esercizi"}

    original = exercises()
    assert original["esercizi:1:17"] == original["esercizi:1:17:2"] == 90
    assert sum(original.values()) == 360
    done = set()
    for key, minutes in [("esercizi:1:17", 90), ("esercizi:1:17:2", None)]:
        db.execute("INSERT INTO plan_done VALUES (?, '2026-12-03T10:00:00', ?)", (key, minutes))
        db.commit()
        done.add(key)
        remaining = exercises()
        assert remaining.keys() == original.keys() - done
        assert max(remaining.values()) <= 90
        assert sum(remaining.values()) == 360


def test_accorpa_le_quote_esatte_prima_di_arrotondare_per_capitolo(db):
    inserisci_corso(db)
    _declare(db, 1, 6, 100)
    for tid in range(1, 201):
        _topic(db, 1, tid, chapter="Primo" if tid <= 100 else "Secondo")
    db.commit()

    exercises = {i["id"]: i["minutes"] for i in demand.demand(TODAY, 1)["items"] if i["kind"] == "esercizi"}
    assert exercises == {f"esercizi:1:cap-{chapter}{suffix}": 90
                         for chapter in ("primo", "secondo") for suffix in ("", ":2")}


def test_accorpa_gli_argomenti_residui_scesi_sotto_quindici_minuti(db):
    inserisci_corso(db)
    _declare(db, 1, 1, 80)
    for tid in range(1, 5):
        _topic(db, 1, tid, chapter="Circuiti")
    db.commit()
    assert "esercizi:1:1" in {i["id"] for i in demand.demand(TODAY, 1)["items"]}

    db.execute("INSERT INTO plan_done VALUES ('esercizi:1:1', '2026-12-03T10:00:00', 15)")
    db.execute("""INSERT INTO study_sessions (course_id, started_at, ended_at, minutes, queue, status)
                  VALUES (1, '2026-12-03T10:00:00', '2026-12-03T10:45:00', 45, '[]', 'completata')""")
    db.commit()

    exercises = {i["id"]: i["minutes"] for i in demand.demand(TODAY, 1)["items"] if i["kind"] == "esercizi"}
    assert exercises == {"esercizi:1:cap-circuiti": 30}
    db.execute("INSERT INTO plan_done VALUES ('esercizi:1:cap-circuiti', '2026-12-03T11:00:00', 30)")
    db.commit()
    assert not any(i["kind"] == "esercizi" for i in demand.demand(TODAY, 1)["items"])


def test_guidata_completata_non_fa_riapparire_la_teoria_del_capitolo(db, ambiente):
    inserisci_corso(db, stage="corrente")
    _declare(db, 1, 1, 80)
    _guided(db, ambiente, 1, 10, 4200)
    _topic(db, 1, 101, lid=10)
    _topic(db, 1, 102, chapter="Circuiti")
    db.commit()

    before = {i["id"]: i["minutes"] for i in demand.demand(TODAY, 1)["items"]}
    assert before["guidata:10"] == 35
    assert before["teoria:1:cap-circuiti"] == 10
    db.executemany("INSERT INTO plan_done VALUES (?, '2026-12-03T10:00:00', ?)", [
        ("teoria:1:cap-circuiti", None), ("guidata:10", 35),
    ])
    db.commit()

    assert not any(i["kind"] == "teoria" for i in demand.demand(TODAY, 1)["items"])


def test_completamento_di_una_parte_di_un_capitolo_accorpato_a_budget_ridotto():
    topics = [{"id": tid, "name": f"Tema {tid}", "chapter": "Circuiti", "gap": 1} for tid in range(1, 21)]
    topics.extend({"id": tid, "name": f"Tema {tid}", "chapter": "Reti", "gap": 5} for tid in (21, 22))
    chapter = "esercizi:1:cap-circuiti"

    def exercises(done):
        return {part.id: part.minutes for part in workload._topic_items(1, "esercizi", 60, topics, topics, done, 90)}

    original = exercises(set())
    assert {chapter, f"{chapter}:2", f"{chapter}:3"} <= original.keys()
    remaining = exercises({chapter})
    assert remaining.keys() == original.keys() - {chapter}
    assert sum(remaining.values()) == 300 and max(remaining.values()) <= 90


def test_migrazione_carico_ripetibile_con_tabella_e_dati_presenti(db):
    inserisci_corso(db)
    _declare(db, 1, 6, 80)
    db.executemany("INSERT INTO study_topics (id, course_id, name) VALUES (?, 1, ?)",
                   [(1, "Alias"), (2, "Canonico")])
    db.execute("UPDATE study_topics SET hidden=3, merged_into=2 WHERE id=1")
    version = next(index for index, sql in enumerate(MIGRATIONS) if "CREATE TABLE IF NOT EXISTS course_workload" in sql)
    db.execute(f"PRAGMA user_version = {version}")
    db.commit()

    _migrate(db)

    assert db.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
    assert db.execute("SELECT prep_percent FROM course_workload WHERE course_id=1").fetchone()[0] == 80
    assert db.execute("SELECT merged_into FROM study_topics WHERE id=1").fetchone()[0] == 2
    db.execute("DELETE FROM study_topics WHERE id=2")
    assert db.execute("SELECT merged_into FROM study_topics WHERE id=1").fetchone()[0] is None


def test_put_validazione_modifica_parziale_evento_e_get(client, db, monkeypatch):
    inserisci_corso(db, 25706, stage="corrente")
    db.commit()
    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    url = "/api/courses/25706/workload"
    for payload in ({}, {"cfu": None}, {"cfu": 0}, {"cfu": 31}, {"cfu": 1.5},
                    {"prep_percent": True}, {"prep_percent": -1}, {"prep_percent": 101}, {"prep": 10}):
        assert client.put(url, json=payload).status_code == 422
    assert client.put("/api/courses/99/workload", json={"cfu": 6}).status_code == 404
    send.assert_not_called()
    assert client.put(url, json={"prep_percent": 0}).status_code == 204
    saved = db.execute("SELECT * FROM course_workload").fetchone()
    assert saved["cfu"] == 12 and saved["cfu_confirmed"] == 0 and saved["prep_percent"] == 0
    assert saved["prep_updated_at"]
    assert client.put(url, json={"cfu": 9}).status_code == 204
    assert db.execute("SELECT prep_updated_at FROM course_workload").fetchone()[0] == saved["prep_updated_at"]
    assert send.call_args_list == [call("studyhub.carico_aggiornato", {"course_id": 25706})] * 2
    result = client.get("/api/plan/workload").json()
    assert result == client.get("/api/plan/demand").json()["workload"]
    assert result["courses"][0]["cfu"] == 9
    assert result["courses"][0]["cfu_confermati"] is True
    assert result["courses"][0]["prep_dichiarata"] is True


def test_cfu_della_sessione_per_il_parziale_degli_annuali(client, db, monkeypatch):
    inserisci_corso(db, 25706, stage="corrente")
    inserisci_corso(db, 7, stage="corrente")
    _declare(db, 7, 12, 50, session_cfu=6)
    inserisci_corso(db, 8, stage="corrente")
    _declare(db, 8, 12, 50, session_cfu=6, until=(TODAY - timedelta(days=1)).isoformat())  # parziale già passato
    db.commit()
    monkeypatch.setattr("studyhub.brain_events.send", Mock())

    rows = {r["course_id"]: r for r in workload.summary(TODAY)["courses"]}
    assert (rows[7]["cfu"], rows[7]["cfu_sessione"], rows[7]["budget_h"], rows[7]["restante_h"]) == (12, 6, 114, 57)
    assert (rows[8]["cfu_sessione"], rows[8]["budget_h"]) == (12, 228)

    url = "/api/courses/25706/workload"
    assert client.put(url, json={"cfu_sessione": 31}).status_code == 422
    db.execute("INSERT INTO exams (course_id, date) VALUES (25706, '2099-02-10')")
    db.commit()
    assert client.put(url, json={"cfu_sessione": 6}).status_code == 204
    assert db.execute("SELECT session_cfu_until FROM course_workload WHERE course_id=25706").fetchone()[0] == "2099-02-10"
    assert client.put(url, json={"prep_percent": 0}).status_code == 204  # non tocca i CFU della sessione
    row = client.get("/api/plan/workload").json()["courses"]
    row = next(r for r in row if r["course_id"] == 25706)
    assert (row["cfu"], row["cfu_sessione"], row["budget_h"]) == (12, 6, 114)
    assert client.put(url, json={"cfu_sessione": 0}).status_code == 204  # 0 = tutto il corso
    row = next(r for r in client.get("/api/plan/workload").json()["courses"] if r["course_id"] == 25706)
    assert (row["cfu_sessione"], row["budget_h"]) == (12, 228)
