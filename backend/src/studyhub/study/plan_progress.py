"""Completamenti del piano e notifiche di ricalcolo al Brain."""
from __future__ import annotations

from datetime import date, datetime

from .. import brain_events
from ..db import session


def record_done(db, item_id: str, minutes: int | None = None) -> bool:
    return db.execute(
        """INSERT INTO plan_done (item_id, done_at, minutes) VALUES (?, ?, ?)
           ON CONFLICT(item_id) DO NOTHING""",
        (item_id, datetime.now().astimezone().isoformat(timespec="seconds"), minutes),
    ).rowcount == 1


def notify_done(item_id: str) -> None:
    brain_events.send("studyhub.blocco_fatto", {"id": item_id})


def mark_done(item_id: str, minutes: int | None = None) -> None:
    with session() as db:
        inserted = record_done(db, item_id, minutes)
    if inserted:
        notify_done(item_id)


def undo_done(item_id: str) -> None:
    with session() as db:
        db.execute("DELETE FROM plan_done WHERE item_id=?", (item_id,))


def skip_day(day: date) -> None:
    brain_events.send("studyhub.giorno_saltato", {"date": day.isoformat()})
