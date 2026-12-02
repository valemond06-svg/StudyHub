"""Domanda di lavoro indipendente dagli orari: il Brain decide quando assegnarla."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from math import ceil

from ..ai import guided
from ..db import session
from ..paths import uni_path
from . import planner
from .exam import calendar, plan_exam_kind
from .mastery import item_states

EXAM_KINDS = {"theory": "teoria", "exercises": "esercizi", "simulation": "simulazione", "fsrs": "ripasso"}
LABELS = {"teoria": "Lettura appunti", "esercizi": "Esercizi", "simulazione": "Simulazione", "ripasso": "Ripasso"}
COURSE_NAMES = {
    22495: "Algebra", 21965: "Analisi 2", 25782: "AMM", 25777: "Elettromagnetismo",
    25706: "Elettronica", 24271: "Metodi statistici",
}


def course_name(course: dict) -> str:
    return (COURSE_NAMES.get(course.get("id")) or course.get("shortname")
            or re.sub(r"\s*[\[(].*$", "", course["fullname"]).strip() or course["fullname"])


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


def _guided_items(db, today: date, end: date, courses: dict, next_exam: dict):
    rows = db.execute(
        """SELECT l.id, l.course_id, l.date, l.title, a.json_path, a.created_at
           FROM lectures l JOIN ai_outputs a ON a.id=(
               SELECT MAX(id) FROM ai_outputs WHERE kind=? AND target_id=l.id
           )
           WHERE NOT EXISTS (SELECT 1 FROM plan_done p WHERE p.item_id='guidata:' || l.id)
           ORDER BY l.id""",
        (guided.KIND,),
    )
    entries, catch_up = [], {}
    for row in rows:
        lid, cid = row["id"], row["course_id"]
        if cid not in courses:
            continue
        earliest = date.fromisoformat((row["date"] or row["created_at"] or today.isoformat())[:10])
        if earliest > end:
            continue
        course = courses[cid]
        exam = next_exam.get(cid)
        exam_day = date.fromisoformat(exam["date"]) if exam else None
        due = earliest + timedelta(days=7)
        if course["stage"] == "arretrato" or due < today:
            # Arretrata (corso vecchio o lezione già oltre i 7 giorni): la scadenza viene scaglionata più sotto, così
            # i 100 arretrati di un corso non passano tutti davanti agli altri esami (02/12/2026).
            catch_up.setdefault(cid, []).append((earliest, lid))
        elif exam_day:
            due = min(due, exam_day - timedelta(days=3))
        entries.append((row, lid, cid, course, exam, exam_day, earliest, due))

    spread = {}
    for cid, lessons in catch_up.items():
        exam = next_exam.get(cid)
        target = (date.fromisoformat(exam["date"]) - timedelta(days=10)) if exam else today + timedelta(days=30)
        target = max(target, today)
        lessons.sort()
        for k, (_, lid) in enumerate(lessons):
            spread[lid] = today + timedelta(days=((target - today).days * (k + 1)) // len(lessons))

    for row, lid, cid, course, exam, exam_day, earliest, due in entries:
        if lid in spread:
            due = spread[lid]
        title, minutes = row["title"], 25
        if row["json_path"]:
            try:
                lesson = json.loads(uni_path(row["json_path"]).read_text(encoding="utf-8"))
                minutes = min(240, max(10, guided.estimated_minutes(lesson)))
                title = lesson.get("titolo") or title
            except (OSError, ValueError, TypeError, KeyError, OverflowError):
                pass  # Conserva la voce se manca l'artefatto locale.
        yield _item(f"guidata:{lid}", cid, course_name(course), f"Lezione guidata: {title}",
                    minutes, 25, earliest, due, 0.8, f"/guidata/{lid}", exam["date"] if exam else None)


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


def _exam_items(db, today: date, course: dict, exams: list[dict], items: list[dict]):
    cid = course["id"]
    topics = [dict(row) for row in db.execute(
        "SELECT id, name, weight FROM study_topics WHERE course_id=? AND hidden=0", (cid,),
    )]
    for exam in exams:
        day = date.fromisoformat(exam["date"])
        if day <= today:
            continue
        for block, lead in planner._exam_blocks(db, exam, items, topics):
            if block["kind"] == "fsrs":
                continue  # Le carte e gli item ricadono nelle voci giornaliere.
            minutes = min(240, max(10, block["minutes"]))
            due = max(today, day - timedelta(days=lead))
            yield _item(exam_item_id(block), cid, course_name(course), exam_block_title(block),
                        minutes, min(25, minutes), today, due, 0.75 - 0.05 * lead,
                        exam_block_link(block), exam["date"])


def demand(today: date, days: int) -> dict:
    """Include scadenze arretrate e le attività disponibili entro l'orizzonte."""
    end = today + timedelta(days=days - 1)
    review_end = min(end, today + timedelta(days=6))
    with session() as db:
        db.execute("BEGIN")
        courses = {r["id"]: dict(r) for r in db.execute("SELECT * FROM courses WHERE active=1 AND passed=0 ORDER BY id")}
        exams = [e for e in calendar(db, today) if e["course_id"] in courses]
        exams_by_course = {cid: [] for cid in courses}
        for exam in exams:
            exams_by_course[exam["course_id"]].append(exam)
        next_exam = {cid: group[0] for cid, group in exams_by_course.items() if group}
        completed = {row[0] for row in db.execute("SELECT item_id FROM plan_done")}
        items = {item["id"]: item for item in _guided_items(db, today, end, courses, next_exam)}
        for cid, course in courses.items():
            states = item_states(db, cid)
            for item in _review_items(db, today, review_end, course, states, next_exam.get(cid)):
                items[item["id"]] = item
            for item in _exam_items(db, today, course, exams_by_course[cid], states):
                # La stessa teoria o esercitazione serve al primo appello che la richiede.
                items.setdefault(item["id"], item)
    return {"generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "exams": [plan_exam(e, course_name(courses[e["course_id"]])) for e in exams],
            "items": [item for key, item in items.items() if key not in completed]}
