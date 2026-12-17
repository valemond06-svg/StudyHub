"""Domanda di lavoro indipendente dagli orari: il Brain decide quando assegnarla."""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
from math import ceil

from ..db import session
from . import workload
from .exam import calendar, plan_exam_kind
from .mastery import item_states
from .workload import course_name as course_name

EXAM_KINDS = {"theory": "teoria", "exercises": "esercizi", "simulation": "simulazione", "fsrs": "ripasso"}
LABELS = {"teoria": "Lettura appunti", "esercizi": "Esercizi", "simulazione": "Simulazione", "ripasso": "Ripasso"}


def plan_exam(exam: dict, course: str) -> dict:
    return {"course_id": exam["course_id"], "course": course, "date": exam["date"],
            "kind": plan_exam_kind(exam["note"])}


def exam_item_id(block: dict, review_day: str | None = None) -> str:
    kind = EXAM_KINDS[block["kind"]]
    if kind == "ripasso":
        key = review_day or block["exam_date"]
    elif kind == "simulazione":
        key = block["exam_id"]
    else:
        key = block["topic_id"] or 0
    return f"{kind}:{block['course_id']}:{key}"


def exam_block_title(block: dict) -> str:
    label = LABELS[EXAM_KINDS[block["kind"]]]
    return f"{label} · {block['topic']}" if block["topic"] else label


def exam_block_link(block: dict) -> str:
    cid, topic, kind = block["course_id"], block["topic_id"], block["kind"]
    if kind == "theory":
        return f"/impara/{topic}?lettura=appunti" if topic else f"/corsi/{cid}?tab=lezioni"
    if kind == "exercises":
        minutes = next((duration for duration in (25, 45, 90) if duration >= block["minutes"]), 90)
        return f"/studio/{cid}?duration={minutes}" + (f"&topic={topic}" if topic else "")
    if kind == "simulation":
        return f"/corsi/{cid}?tab=esame#simulazioni"
    return f"/flashcard?corso={cid}&ripasso=1"


def _item(item_id: str, course_id: int, course: str, title: str, minutes: int, min_block: int,
          earliest: date, due: date | None, priority: float, link: str, exam_date: str | None) -> dict:
    return {
        "id": item_id, "course_id": course_id, "course": course, "kind": item_id.split(":", 1)[0],
        "title": title, "minutes": minutes, "min_block": min_block, "earliest": earliest.isoformat(),
        "due": due.isoformat() if due else None, "priority": priority, "link": link, "exam_date": exam_date,
    }


def _planned_items(today: date, end: date, course: dict, exam: dict | None, items: list[workload.WorkItem]):
    cid, name = course["id"], course_name(course)
    exam_day = date.fromisoformat(exam["date"]) if exam else None
    exam_date = exam["date"] if exam else None
    lead_times = {"teoria": 5, "esercizi": 3, "simulazione": 2}
    to_spread = sorted(
        ((item.lesson_day, item.id) for item in items if item.lesson_day is not None
         and (course["stage"] == "arretrato" or item.lesson_day + timedelta(days=7) < today)),
    )
    target = max(today, exam_day - timedelta(days=10)) if exam_day else today + timedelta(days=30)
    spread = {item_id: today + timedelta(days=((target - today).days * (index + 1)) // len(to_spread))
              for index, (_, item_id) in enumerate(to_spread)}

    for item in items:
        if item.kind == "guidata":
            earliest = item.lesson_day
            if earliest > end:
                continue
            due = earliest + timedelta(days=7)
            if item.id in spread:
                due = spread[item.id]
            elif exam_day:
                due = min(due, exam_day - timedelta(days=3))
            due = max(earliest, due)
            title = f"Lezione guidata: {item.title}"
            link = f"/lezione/{item.id.split(':')[1]}/guidata"
            yield _item(item.id, cid, name, title, item.minutes, min(25, item.minutes),
                        earliest, due, 0.8, link, exam_date)
            continue

        kind = next(key for key, value in EXAM_KINDS.items() if value == item.kind)
        lead = lead_times[item.kind]
        deadline = item.exam_day or exam_day
        due = max(today, deadline - timedelta(days=lead)) if deadline else None
        block = {"course_id": cid, "kind": kind, "topic_id": item.topic_id, "topic": item.title,
                 "minutes": item.minutes}
        min_block = item.minutes if item.kind == "simulazione" else min(25, item.minutes)
        yield _item(item.id, cid, name, exam_block_title(block), item.minutes, min_block,
                    today, due, 0.75 - 0.05 * lead, exam_block_link(block), deadline.isoformat() if deadline else None)


def _review_items(db, today: date, end: date, course: dict, items: list[dict], exam: dict | None):
    cid = course["id"]
    def day_due(due: str) -> date:
        return max(today, datetime.fromisoformat(due).astimezone().date())

    cards = Counter(day_due(r[0]) for r in db.execute(
        "SELECT due FROM flashcards WHERE course_id=? AND suspended=0 AND due IS NOT NULL", (cid,),
    ))
    questions = Counter(day_due(item["due"]) for item in items if item["due"] is not None)
    for day, count in sorted((cards + questions).items()):
        if day > end:
            break
        minutes = min(30, max(10, ceil(count / 3)))
        link = f"/flashcard?corso={cid}&ripasso=1" if cards[day] else f"/studio/{cid}?duration=25"
        yield _item(f"ripasso:{cid}:{day}", cid, course_name(course), "Ripasso FSRS", minutes, minutes,
                    day, day, 1.0, link, exam["date"] if exam else None)


def demand(today: date, days: int) -> dict:
    """Include scadenze arretrate e le attività disponibili entro l'orizzonte."""
    end = today + timedelta(days=days - 1)
    review_end = min(end, today + timedelta(days=6))
    with session() as db:
        db.execute("BEGIN")
        courses = workload.active_courses(db)
        exams = [exam for exam in calendar(db, today) if exam["course_id"] in courses]
        next_exam = {}
        for exam in exams:
            next_exam.setdefault(exam["course_id"], exam)
        done = db.execute("SELECT item_id, minutes, done_at FROM plan_done").fetchall()
        completed = {row["item_id"] for row in done}
        states = {cid: item_states(db, cid) for cid in courses}
        summary, allocations = workload.calculate(db, today, courses, exams, states, done)
        items = []
        for cid, course in courses.items():
            items.extend(_review_items(db, today, review_end, course, states[cid], next_exam.get(cid)))
            items.extend(_planned_items(today, end, course, next_exam.get(cid), allocations[cid]))
    return {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "exams": [plan_exam(e, course_name(courses[e["course_id"]])) for e in exams],
            "items": [item for item in items if item["id"] not in completed], "workload": summary}
