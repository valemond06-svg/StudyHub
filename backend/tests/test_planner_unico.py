import json
import os
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, call

import pytest
from conftest import inserisci_corso

from studyhub import db as dbmod
from studyhub.ai import guided
from studyhub.study import demand, focus, plan_progress
from studyhub.study import session as studio


def _guided(db, ambiente, lid, cid, day):
    lesson = {"titolo": f"Argomento {lid}", "momenti": [
        {"inizio_s": 0, "fine_s": 150, "quaderno": {"minuti": 8}},
        {"inizio_s": 180, "fine_s": 360, "quaderno": {"minuti": 10}},
    ]}
    path = f"guidata-{lid}.json"
    (ambiente / "uni" / path).write_text(json.dumps(lesson), encoding="utf-8")
    db.execute("INSERT INTO lectures (id, course_id, title, folder, date) VALUES (?,?,?,?,?)",
               (lid, cid, f"Lezione {lid}", f"l{lid}", day.isoformat()))
    db.execute("""INSERT INTO ai_outputs (kind, target_id, course_id, input_hash, json_path)
                  VALUES ('guided_lesson', ?, ?, 'h', ?)""", (lid, cid, path))


def test_demand_id_stabili_scadenze_e_completamenti(ambiente, db, monkeypatch):
    today = date(2026, 12, 2)
    inserisci_corso(db, 1, "Elettronica (2026/2027)", stage="corrente")
    inserisci_corso(db, 2, "Algebra", stage="arretrato")
    inserisci_corso(db, 3, "Corso inattivo", active=0)
    _guided(db, ambiente, 10, 1, today)
    _guided(db, ambiente, 11, 1, today + timedelta(days=4))
    _guided(db, ambiente, 12, 2, today - timedelta(days=200))
    _guided(db, ambiente, 13, 3, today)
    db.executemany("INSERT INTO exams (course_id, date, note) VALUES (?,?,?)", [
        (1, "2026-12-10", None), (2, "2027-01-18", "obiettivo provvisorio"),
    ])
    db.execute("INSERT INTO study_topics (id, course_id, name) VALUES (17, 1, 'Circuiti')")
    db.commit()
    monkeypatch.setattr("studyhub.brain_events.send", Mock())

    result = demand.demand(today, 70)
    items = {item["id"]: item for item in result["items"]}
    assert set(items) == {i["id"] for i in demand.demand(today + timedelta(days=1), 70)["items"]}
    assert len(items) == len(result["items"])
    assert guided.get(10)["estimated_minutes"] == 32
    assert items["guidata:10"]["minutes"] == 30
    assert items["guidata:10"]["course"] == "Elettronica"
    assert items["guidata:10"]["earliest"] == "2026-12-02"
    assert items["guidata:10"]["due"] == items["guidata:11"]["due"] == "2026-12-07"
    assert items["guidata:12"]["due"] == "2027-01-08"
    assert "guidata:13" not in items
    assert items["teoria:1:17"]["due"] == "2026-12-05"
    assert items["esercizi:1:17"]["link"].endswith("&topic=17")
    assert [e["kind"] for e in result["exams"]] == ["appello", "obiettivo"]
    assert "guidata:11" not in {i["id"] for i in demand.demand(today, 4)["items"]}

    plan_progress.mark_done("guidata:10")
    plan_progress.mark_done("esercizi:1:17")
    remaining = {i["id"] for i in demand.demand(today, 70)["items"]}
    assert {"guidata:10", "esercizi:1:17"}.isdisjoint(remaining)
    assert "esercizi:1:17:2" in remaining


def test_demand_scagliona_le_guidate_arretrate_per_data(ambiente, db):
    today = date(2026, 12, 2)
    exam_day = today + timedelta(days=50)
    deadline = exam_day - timedelta(days=10)
    recent_day = today - timedelta(days=7)
    inserisci_corso(db, 1, "Elettronica", stage="corrente")
    overdue_ids = (13, 10, 12, 11)
    for lid, days_ago in zip(overdue_ids, (40, 30, 20, 8), strict=True):
        _guided(db, ambiente, lid, 1, today - timedelta(days=days_ago))
    _guided(db, ambiente, 14, 1, recent_day)
    db.execute("INSERT INTO exams (course_id, date) VALUES (?,?)", (1, exam_day.isoformat()))
    db.commit()

    items = {item["id"]: item for item in demand.demand(today, 70)["items"]}
    due_dates = [date.fromisoformat(items[f"guidata:{lid}"]["due"]) for lid in overdue_ids]
    first, second, third, last = due_dates
    assert today < first < second < third < last == deadline
    assert items["guidata:14"]["due"] == (recent_day + timedelta(days=7)).isoformat()


def test_demand_ripasso_fsrs_per_corso_e_giorno(db):
    today = date(2026, 12, 2)
    inserisci_corso(db)
    db.execute("INSERT INTO study_topics (id, course_id, name) VALUES (17, 1, 'Integrali')")
    db.execute("INSERT INTO study_units (id, course_id, kind, ref_id) VALUES (1, 1, 'documento', 1)")
    db.execute("""INSERT INTO study_items (course_id, unit_id, topic_id, kind, prompt_md, answer_md, due)
                  VALUES (1, 1, 17, 'aperta', 'd', 'r', '2026-12-04T12:00:00'),
                         (1, 1, 17, 'aperta', 'd', 'r', '2026-12-05T12:00:00')""")
    db.executemany(
        "INSERT INTO flashcards (course_id, front, back, fsrs, due, suspended) VALUES (1,'f','b','{}',?,?)",
        [("2026-12-01T12:00:00", 0)] * 31 + [
            ("2026-12-04T12:00:00", 0), ("2026-12-08T12:00:00", 1), ("2026-12-09T12:00:00", 0),
        ],
    )
    db.commit()
    items = [item for item in demand.demand(today, 70)["items"] if item["kind"] == "ripasso"]
    assert [(i["id"], i["minutes"], i["min_block"], i["earliest"], i["due"]) for i in items] == [
        ("ripasso:1:2026-12-02", 11, 11, "2026-12-02", "2026-12-02"),
        ("ripasso:1:2026-12-04", 10, 10, "2026-12-04", "2026-12-04"),
        ("ripasso:1:2026-12-05", 10, 10, "2026-12-05", "2026-12-05"),
    ]
    assert items[-1]["link"] == "/studio/1?duration=25"


def test_demand_done_annulla_e_eventi(client, db, ambiente, monkeypatch):
    today = date.today().isoformat()
    inserisci_corso(db)
    _guided(db, ambiente, 10, 1, date.today())
    db.commit()
    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    assert client.get("/api/plan/demand?days=0").status_code == 422
    assert "guidata:10" in {item["id"] for item in client.get("/api/plan/demand").json()["items"]}
    for _ in range(2):
        assert client.post("/api/plan/done", json={"id": "guidata:10", "minutes": 32}).status_code == 204
    assert "guidata:10" not in {item["id"] for item in client.get("/api/plan/demand").json()["items"]}
    assert db.execute("SELECT item_id, minutes FROM plan_done").fetchall()[0][:] == ("guidata:10", 32)
    for _ in range(2):
        assert client.delete("/api/plan/done/guidata%3A10").status_code == 204
    assert "guidata:10" in {item["id"] for item in client.get("/api/plan/demand").json()["items"]}
    assert client.post("/api/plan/skip", json={"date": today}).status_code == 204
    assert send.call_args_list == [
        call("studyhub.blocco_fatto", {"id": "guidata:10"}),
        call("studyhub.giorno_saltato", {"date": today}),
    ]


def _schedule(now):
    day = now.date().isoformat()
    return {
        "generated_at": now.isoformat(),
        "blocks": [{"id": f"esercizi:1:17@{day}", "item_id": "esercizi:1:17", "date": day,
                    "start": "15:40", "end": "16:35", "minutes": 55, "course": "Algebra", "kind": "esercizi",
                    "title": "Cambio di base", "link": "/studio/1?topic=17", "done": False}],
        "unscheduled": [{"item_id": "teoria:1:17", "course": "Algebra", "minutes": 50,
                         "due": day, "reason": "Capienza esaurita"}],
        "capacity": {day: {"cap": 180, "used": 55, "free_slots": 2}},
        "exams": [{"course_id": 1, "course": "Algebra", "date": day, "kind": "obiettivo"}],
    }


def test_scheduled_legge_brain_e_applica_completamento_locale(client, ambiente, monkeypatch):
    monkeypatch.setattr("studyhub.config.LOCAL_DIR", ambiente)
    monkeypatch.setattr("studyhub.brain_events.send", Mock())
    source = _schedule(datetime.now().astimezone())
    path = ambiente / "brain_schedule.json"
    path.write_text(json.dumps(source), encoding="utf-8")

    response = client.get("/api/plan/scheduled")
    assert not response.json()["stale"]
    assert response.json()["blocks"] == [dict(source["blocks"][0], course_id=1)]
    assert response.json()["unscheduled"] == source["unscheduled"]
    assert response.json()["exams"] == source["exams"]
    assert client.post("/api/plan/done", json={"id": "esercizi:1:17"}).status_code == 204
    assert client.get("/api/plan/scheduled").json()["blocks"][0]["done"]
    assert client.delete("/api/plan/done/esercizi:1:17").status_code == 204
    assert not client.get("/api/plan/scheduled").json()["blocks"][0]["done"]


@pytest.mark.parametrize("file_state", ["missing", "old_mtime", "old_generated_at", "invalid"])
def test_scheduled_ripiego_settimanale(client, db, ambiente, monkeypatch, file_state):
    monkeypatch.setattr("studyhub.config.LOCAL_DIR", ambiente)
    inserisci_corso(db)
    db.execute("INSERT INTO exams (course_id, date) VALUES (1, ?)", ((date.today() + timedelta(days=4)).isoformat(),))
    db.commit()
    now = datetime.now().astimezone()
    old = now - timedelta(hours=37)
    path = ambiente / "brain_schedule.json"
    if file_state != "missing":
        source = {} if file_state == "invalid" else _schedule(old if file_state == "old_generated_at" else now)
        path.write_text(json.dumps(source), encoding="utf-8")
        if file_state == "old_mtime":
            os.utime(path, (old.timestamp(), old.timestamp()))
    result = client.get("/api/plan/scheduled").json()
    assert result["stale"] and result["generated_at"] is None
    assert len(result["capacity"]) == 7
    assert result["blocks"] and all(b["start"] is None for b in result["blocks"])
    assert result["exams"][0]["kind"] == "appello"


def test_focus_scaduto_e_chiuso_una_sola_volta(client, db, monkeypatch):
    inserisci_corso(db)
    db.commit()
    now = datetime(2026, 12, 2, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(focus, "_now", lambda: now)
    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    started = client.post("/api/focus/start", json={
        "course_id": 1, "planned_seconds": 1500, "block_id": "esercizi:1:17",
    })
    assert started.status_code == 201
    sid = started.json()["id"]
    assert db.execute("SELECT COUNT(*) FROM plan_done").fetchone()[0] == 0
    now += timedelta(minutes=25)
    assert client.get("/api/focus").json()["sessions"][0]["status"] == "stopped"
    assert client.post(f"/api/focus/{sid}/stop").status_code == 200
    assert db.execute("SELECT item_id, minutes FROM plan_done").fetchone()[:] == ("esercizi:1:17", 25)
    send.assert_called_once_with("studyhub.blocco_fatto", {"id": "esercizi:1:17"})


def test_studio_persiste_il_blocco_e_lo_segna_solo_alla_conclusione(client, db, monkeypatch):
    inserisci_corso(db)
    db.execute("INSERT INTO study_topics (id, course_id, name) VALUES (17, 1, 'Sistemi')")
    db.commit()
    monkeypatch.setattr(studio, "build_queue", lambda *_: ([{"t": "scheda", "topic": 17}], {}))
    monkeypatch.setattr("studyhub.study.lesson.request", Mock())
    send = Mock()
    monkeypatch.setattr("studyhub.brain_events.send", send)
    started = client.post("/api/study/1/sessions", json={"minutes": 25, "block_id": "teoria:1:17"})
    assert started.status_code == 200
    sid = started.json()["id"]
    assert client.get("/api/study/1/sessions/open").json()["id"] == sid
    assert db.execute("SELECT COUNT(*) FROM plan_done").fetchone()[0] == 0
    for _ in range(2):
        assert client.post(f"/api/study/sessions/{sid}/finish").status_code == 200
    assert db.execute("SELECT item_id FROM plan_done").fetchone()[0] == "teoria:1:17"
    send.assert_called_once_with("studyhub.blocco_fatto", {"id": "teoria:1:17"})


def test_migrazione_obiettivi_attivi_senza_esame_futuro_e_idempotente(db):
    ids = (22495, 25706, 25291, 25713, 25782, 21965, 24271, 25777)
    for cid in ids:
        inserisci_corso(db, cid, stage="arretrato" if cid in {22495, 21965} else "corrente")
    db.execute("UPDATE courses SET active=0 WHERE id=25782")
    db.execute("INSERT INTO exams (course_id, date) VALUES (25706, '2027-01-22')")
    db.execute("INSERT INTO exams (course_id, date) VALUES (21965, '2026-01-10')")
    db.create_function("date", 2, lambda *_: "2026-12-02")
    targets = next(sql for sql in dbmod.MIGRATIONS if "WITH targets(course_id, day, stage)" in sql)
    db.executescript(targets)
    db.executescript(targets)

    rows = db.execute("SELECT course_id, date, note FROM exams WHERE date >= '2026-12-02' ORDER BY date").fetchall()
    assert {r[0] for r in rows} == set(ids) - {25782}
    assert len(rows) == len(ids) - 1
    assert rows[0][:] == (22495, "2027-01-18", "obiettivo provvisorio")
    assert rows[1][:] == (25706, "2027-01-22", None)
    assert (21965, "2027-02-08", "obiettivo provvisorio") in [r[:] for r in rows]
    days = [date.fromisoformat(r[1]) for r in rows]
    assert all((b - a).days >= 4 for a, b in zip(days, days[1:]))
