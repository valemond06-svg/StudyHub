"""Vista locale del calendario del Brain, con ripiego sul piano settimanale."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from typing import Literal

from pydantic import BaseModel

from .. import config
from ..db import session
from . import planner
from .demand import EXAM_KINDS, course_name, exam_block_link, exam_block_title, exam_item_id, plan_exam
from .exam import calendar

MAX_AGE = timedelta(hours=36)


class ScheduledBlock(BaseModel):
    id: str
    item_id: str
    date: date
    start: time
    end: time
    minutes: int
    course: str
    kind: Literal["guidata", "ripasso", "teoria", "esercizi", "simulazione"]
    title: str
    link: str
    done: bool


class UnscheduledItem(BaseModel):
    item_id: str
    course: str
    minutes: int
    due: date | None
    reason: str


class ScheduledExam(BaseModel):
    course_id: int
    course: str
    date: date
    kind: Literal["obiettivo", "appello"]


class DayCapacity(BaseModel):
    cap: int
    used: int
    free_slots: int


class Schedule(BaseModel):
    generated_at: datetime
    blocks: list[ScheduledBlock]
    unscheduled: list[UnscheduledItem]
    exams: list[ScheduledExam]
    capacity: dict[date, DayCapacity]


def _read(now: datetime) -> dict | None:
    path = config.LOCAL_DIR / "brain_schedule.json"
    try:
        if now.timestamp() - path.stat().st_mtime > MAX_AGE.total_seconds():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        generated = Schedule.model_validate(data).generated_at
        if now - generated.astimezone() <= MAX_AGE:
            return data
    except (OSError, ValueError, OverflowError):
        pass
    return None


def _fallback(start: date | None, missed_day: date | None) -> dict:
    week = planner.week_plan(start, missed_day)
    blocks, unscheduled, capacity = [], [], {}
    for day in week["days"]:
        day_key = day["day"]
        capacity[day_key] = {"cap": day["available_minutes"], "used": day["planned_minutes"], "free_slots": 0}
        for b in day["blocks"]:
            item_id = exam_item_id(b, day_key)
            blocks.append({
                "id": f"{b['id']}@{day_key}", "item_id": item_id, "date": day_key, "start": None, "end": None,
                "minutes": b["minutes"], "course_id": b["course_id"], "course": b["course"],
                "kind": EXAM_KINDS[b["kind"]], "title": exam_block_title(b), "link": exam_block_link(b),
            })
    for b in week["unscheduled"]:
        unscheduled.append({
            "item_id": exam_item_id(b), "course": b["course"], "minutes": b["minutes"], "due": b["exam_date"],
            "title": exam_block_title(b), "reason": "Nessuno spazio prima dell’appello",
        })
    legacy_blocks = {b["id"]: b for b in week["unscheduled"]}
    legacy_blocks.update((b["id"], b) for day in week["days"] for b in day["blocks"])
    changes = []
    for change in week["changes"]:
        block = legacy_blocks.get(change["block_id"])
        if block:
            changes.append(dict(change, title=exam_block_title(block), course=block["course"]))
    return {
        "generated_at": None, "blocks": blocks, "unscheduled": unscheduled, "capacity": capacity,
        "exams": [plan_exam(e, course_name({"id": e["course_id"], "fullname": e["course"]})) for e in week["exams"]],
        "changes": changes,
    }


def _with_progress(data: dict, today: date) -> dict:
    with session() as db:
        db.execute("BEGIN")
        completed = {r[0] for r in db.execute("SELECT item_id FROM plan_done")}
        lecture_courses = dict(db.execute("SELECT id, course_id FROM lectures"))
        local_exams = calendar(db, today)
    for block in data["blocks"]:
        kind, _, key = block["item_id"].partition(":")
        number = key.split(":", 1)[0]
        course_id = int(number) if number.isascii() and number.isdecimal() and len(number) <= 18 else None
        if kind == "guidata":
            course_id = lecture_courses.get(course_id)
        if course_id is not None:
            block["course_id"] = course_id
        # Lo stato locale riflette subito sia il completamento sia l'annullamento.
        block["done"] = block["item_id"] in completed
    data["unscheduled"] = [item for item in data["unscheduled"] if item["item_id"] not in completed]
    return dict(data, today=today.isoformat(), local_exams=local_exams)


def scheduled(start: date | None = None, missed_day: date | None = None) -> dict:
    now = datetime.now().astimezone()
    data = _read(now)
    stale = data is None
    if data is None:
        data = _fallback(start, missed_day if missed_day == now.date() else None)
    return dict(_with_progress(data, now.date()), stale=stale)
