"""Completamenti del piano e notifiche di ricalcolo al Brain."""
from __future__ import annotations

from datetime import date, datetime

from .. import brain_events
from ..db import session


def record_done(db, item_id: str, minutes: int | None = None) -> bool:
    inserted = db.execute(
        """INSERT INTO plan_done (item_id, done_at, minutes) VALUES (?, ?, ?)
           ON CONFLICT(item_id) DO NOTHING""",
        (item_id, datetime.now().astimezone().isoformat(timespec="seconds"), minutes),
    ).rowcount == 1
    if inserted:
        mark_covered_by_lecture(db, item_id)
    return inserted


def notify_done(item_id: str) -> None:
    brain_events.send("studyhub.blocco_fatto", {"id": item_id})


def mark_covered_by_lecture(db, item_id: str) -> int:
    """Una lezione guidata finita (anche ascoltata) segna come fatti gli argomenti di quella lezione."""
    kind, _, raw = item_id.partition(":")
    if kind != "guidata" or not raw.isascii() or not raw.isdecimal() or len(raw) > 19 or int(raw) >= 2**63:
        return 0
    return db.execute(
        """INSERT INTO topic_coverage_manual (topic_id, covered_on, note)
           SELECT id, ?, ? FROM study_topics WHERE lecture_id=? AND hidden=0
           ON CONFLICT(topic_id) DO NOTHING""", (date.today().isoformat(), "plan:" + item_id, int(raw)),
    ).rowcount


def mark_done(item_id: str, minutes: int | None = None) -> None:
    with session() as db:
        inserted = record_done(db, item_id, minutes)
    if inserted:
        notify_done(item_id)


def undo_done(item_id: str) -> None:
    with session() as db:
        removed = db.execute("DELETE FROM plan_done WHERE item_id=?", (item_id,)).rowcount
        if removed and item_id.startswith("guidata:"):
            db.execute("DELETE FROM topic_coverage_manual WHERE note=?", ("plan:" + item_id,))


def skip_day(day: date) -> None:
    brain_events.send("studyhub.giorno_saltato", {"date": day.isoformat()})
