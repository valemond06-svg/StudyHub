"""Una lezione guidata completata segna come fatti gli argomenti della lezione; il link del piano apre la pagina."""
from __future__ import annotations

from unittest.mock import Mock

from conftest import inserisci_corso

from studyhub.study import plan_progress


def test_guidata_completata_segna_gli_argomenti_della_lezione(db, monkeypatch):
    monkeypatch.setattr("studyhub.brain_events.send", Mock())
    cid = inserisci_corso(db)
    db.execute("INSERT INTO lectures (id, course_id, title, folder) VALUES (10, ?, 'L10', 'l10')", (cid,))
    db.execute("INSERT INTO study_topics (id, course_id, name, lecture_id) VALUES (1, ?, 'Integrali', 10)", (cid,))
    db.execute("INSERT INTO study_topics (id, course_id, name, lecture_id) VALUES (2, ?, 'Limiti', 11)", (cid,))
    db.commit()

    plan_progress.mark_done("guidata:10", 20)
    plan_progress.mark_done("guidata:10", 20)  # idempotente

    righe = db.execute("SELECT topic_id FROM topic_coverage_manual").fetchall()
    assert [r["topic_id"] for r in righe] == [1]
    plan_progress.undo_done("guidata:10")
    assert not db.execute("SELECT * FROM topic_coverage_manual").fetchone()
    db.execute("INSERT INTO topic_coverage_manual(topic_id, covered_on) VALUES(1, '2026-01-01')")
    db.commit()
    plan_progress.mark_done("guidata:10")
    plan_progress.undo_done("guidata:10")
    assert db.execute("SELECT covered_on FROM topic_coverage_manual").fetchone()[0] == "2026-01-01"


def test_id_non_guidati_non_toccano_la_copertura(db, monkeypatch):
    monkeypatch.setattr("studyhub.brain_events.send", Mock())
    inserisci_corso(db)
    db.commit()
    plan_progress.mark_done("esercizi:1:17")
    assert db.execute("SELECT COUNT(*) FROM topic_coverage_manual").fetchone()[0] == 0


def test_sessione_seguita_e_ripetuta(db):
    cid = inserisci_corso(db)
    db.execute("INSERT INTO lectures (id, course_id, title, folder) VALUES (10, ?, 'L10', 'l10')", (cid,))
    for i in (0, 1):
        db.execute("INSERT INTO study_topics (id, course_id, name, lecture_id, hidden) VALUES (?, ?, ?, 10, ?)",
                   (i + 1, cid, str(i), i))
    assert plan_progress.record_done(db, "guidata:10")
    assert [r[0] for r in db.execute("SELECT topic_id FROM topic_coverage_manual")] == [1]
    db.execute("DELETE FROM topic_coverage_manual")
    assert not plan_progress.record_done(db, "guidata:10")
    assert not db.execute("SELECT * FROM topic_coverage_manual").fetchone()
    for raw in ("²", "9" * 25, "9223372036854775808"):
        assert not plan_progress.mark_covered_by_lecture(db, "guidata:" + raw)
