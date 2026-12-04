"""Stima del lavoro individuale a partire dai CFU e dalla preparazione del corso."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from math import ceil, floor, isfinite
from sqlite3 import Connection

from .. import brain_events
from ..ai import guided
from ..db import session
from ..paths import uni_path
from . import coverage
from .exam import calendar
from .mastery import item_states, topic_mastery

COURSE_NAMES = {
    22495: "Algebra", 21965: "Analisi 2", 25782: "AMM", 25777: "Elettromagnetismo",
    25706: "Elettronica", 24271: "Metodi statistici",
}
PLAN_KINDS = {"teoria", "esercizi", "simulazione", "ripasso"}
BREAKDOWN = {"guidata": "guidate", "teoria": "teoria", "esercizi": "esercizi", "simulazione": "simulazioni"}
NOTES_MINUTES_PER_PAGE = 20


@dataclass(frozen=True)
class WorkItem:
    id: str
    kind: str
    minutes: int
    title: str | None = None
    topic_id: int | None = None
    lesson_day: date | None = None
    exam_day: date | None = None


def course_name(course: dict) -> str:
    return (COURSE_NAMES.get(course.get("id")) or course.get("shortname")
            or re.sub(r"\s*[\[(].*$", "", course["fullname"]).strip() or course["fullname"])


def active_courses(db: Connection) -> dict[int, dict]:
    """Solo i corsi da preparare. Le cartelle locali senza corso Moodle (id negativo, es. 1_Anno/Progetti) in stadio
    «archivio» non hanno esame: prima valevano un intero carico (114 h il 04/12)."""
    return {r["id"]: dict(r) for r in db.execute(
        """SELECT * FROM courses WHERE active=1 AND passed=0 AND NOT (id < 0 AND stage = 'archivio')
           ORDER BY id""")}


def _default_cfu(course_id: int) -> tuple[int, bool]:
    return {25706: 12, 21965: 9}.get(course_id, 6), course_id == 25291


def _default_prep(stage: str, today: date, lesson_days: list[date | None]) -> float:
    if stage == "arretrato":
        return 35
    if stage == "corrente":
        dated = [day for day in lesson_days if day is not None]
        held = sum(day <= today for day in dated)
        return 15 + 25 * held / len(dated) if dated else 15
    return 0


def save(course_id: int, cfu: int | None, prep_percent: int | None, session_cfu: int | None = None) -> None:
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM courses WHERE id=?", (course_id,)).fetchone():
            raise LookupError("Corso non trovato")
        save_declaration(db, course_id, cfu, prep_percent, session_cfu)
    brain_events.send("studyhub.carico_aggiornato", {"course_id": course_id})


def save_declaration(db: Connection, course_id: int, cfu: int | None, prep_percent: int | None,
                     session_cfu: int | None = None) -> None:
    """session_cfu: CFU da preparare in questa sessione (parziale degli annuali); 0 = tutto il corso."""
    default_cfu, confirmed = _default_cfu(course_id)
    now = datetime.now().astimezone().isoformat()
    until = None
    if session_cfu:
        # Il parziale si riferisce al prossimo appello; senza appello noto vale per circa una sessione.
        today = date.today().isoformat()
        until = db.execute("SELECT MIN(date) FROM exams WHERE course_id=? AND date >= ?",
                           (course_id, today)).fetchone()[0]
        until = (until or (date.today() + timedelta(days=120)).isoformat())[:10]
    db.execute(
        """INSERT INTO course_workload (course_id, cfu, cfu_confirmed, prep_percent, prep_updated_at, session_cfu,
                                       session_cfu_until)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(course_id) DO UPDATE SET
             cfu=COALESCE(?, course_workload.cfu),
             cfu_confirmed=CASE WHEN ? IS NULL THEN course_workload.cfu_confirmed ELSE 1 END,
             prep_percent=COALESCE(excluded.prep_percent, course_workload.prep_percent),
             prep_updated_at=COALESCE(excluded.prep_updated_at, course_workload.prep_updated_at),
             session_cfu=CASE WHEN ? IS NULL THEN course_workload.session_cfu ELSE excluded.session_cfu END,
             session_cfu_until=CASE WHEN ? IS NULL THEN course_workload.session_cfu_until
                                    ELSE excluded.session_cfu_until END""",
        (course_id, default_cfu if cfu is None else cfu, cfu is not None or confirmed,
         prep_percent, now if prep_percent is not None else None, session_cfu or None, until,
         cfu, cfu, session_cfu, session_cfu),
    )


def _plan_course(item_id: str, lecture_courses: dict[int, int]) -> int | None:
    kind, _, key = item_id.partition(":")
    number, separator, _ = key.partition(":")
    if not number.isascii() or not number.isdecimal() or len(number) > 19:
        return None
    if kind == "guidata":
        return lecture_courses.get(int(number))
    if kind in PLAN_KINDS and separator:
        return int(number)
    return None


def _credits(db: Connection, courses: dict, declarations: dict, lecture_courses: dict, done: list) -> Counter:
    cutoff = {cid: datetime.fromisoformat(row["prep_updated_at"]).astimezone()
              for cid, row in declarations.items() if row["prep_updated_at"]}
    standalone = Counter()
    linked = defaultdict(Counter)

    def add(cid, block, at, source, minutes):
        if cid not in courses or (cid in cutoff and datetime.fromisoformat(at).astimezone() <= cutoff[cid]):
            return
        if block:
            linked[cid, block][source] += minutes
        else:
            standalone[cid] += minutes

    for row in done:
        if row["minutes"] and row["minutes"] > 0:
            add(_plan_course(row["item_id"], lecture_courses),
                row["item_id"], row["done_at"], "plan", row["minutes"])
    for row in db.execute(
        """SELECT course_id, block_id, ended_at, minutes FROM study_sessions
           WHERE status='completata' AND ended_at IS NOT NULL AND minutes>0"""
    ):
        add(row["course_id"], row["block_id"], row["ended_at"], "study", row["minutes"])
    for row in db.execute(
        """SELECT course_id, block_id, stopped_at, actual_seconds FROM focus_sessions
           WHERE kind='focus' AND stopped_at IS NOT NULL AND actual_seconds>0"""
    ):
        add(row["course_id"], row["block_id"], row["stopped_at"], "focus", row["actual_seconds"] / 60)
    for (cid, _), sources in linked.items():
        focus = sources["focus"]
        plan = sources["plan"]
        # Il timer registra lo stesso completamento anche in plan_done, arrotondato al minuto.
        if focus and plan == floor(focus + 0.5):
            plan = 0
        standalone[cid] += max(plan, sources["study"], focus)
    return standalone


def _round_units(minutes: float) -> int:
    return floor(minutes / 5 + 0.5)


def _split(item: WorkItem) -> list[WorkItem]:
    parts = ceil(item.minutes / 90)
    if not parts:
        return []
    units, extra = divmod(item.minutes // 5, parts)
    return [replace(item, id=item.id if index == 0 else f"{item.id}:{index + 1}",
                    minutes=5 * (units + (index < extra))) for index in range(parts)]


def _weighted_units(total: int, weights: list[float]) -> list[int]:
    if not weights:
        return []
    sum_weights = sum(weights)
    exact = [total * weight / sum_weights for weight in weights]
    units = [floor(value) for value in exact]
    order = sorted(range(len(weights)), key=lambda index: (units[index] - exact[index], index))
    for index in order[:total - sum(units)]:
        units[index] += 1
    if total >= len(weights):
        # Mantiene almeno uno scatto per voce quando il budget lo consente.
        missing = [index for index, value in enumerate(units) if value == 0]
        for index in sorted(range(len(units)), key=units.__getitem__, reverse=True):
            transfer = min(len(missing), units[index] - 1)
            if transfer <= 0:
                break
            units[index] -= transfer
            for _ in range(transfer):
                units[missing.pop()] = 1
    return units


def _chapter_slugs(topics: list[dict]) -> dict[str, str]:
    groups = defaultdict(list)
    for name in sorted({topic["chapter"].strip() for topic in topics if (topic["chapter"] or "").strip()}):
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
        slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")
        groups[slug[:115].rstrip("-")].append(name)
    return {
        name: slug if slug and len(names) == 1 and slug != "corso" and not re.fullmatch(r"unita-\d+", slug)
        else f"{slug or 'capitolo'}-{hashlib.sha256(name.encode()).hexdigest()[:10]}"
        for slug, names in groups.items() for name in names
    }


def _topic_items(cid: int, kind: str, units: int, topics: list[dict],
                 eligible: list[dict], done: set[str], initial_units: int) -> list[WorkItem]:
    prefix = f"{kind}:{cid}:"
    ids = {key for key in done if key.startswith(prefix)}
    sizing_units = initial_units or units
    if not topics:
        candidates = [WorkItem(f"{kind}:{cid}:0", kind, sizing_units * 5)]
        return _allocate_parts(candidates, units, ids)
    slugs = _chapter_slugs(topics)
    total_gap = sum(topic["gap"] for topic in eligible)
    groups = {}
    weights = Counter()
    for topic in eligible:
        chapter = (topic["chapter"] or "").strip()
        if chapter:
            key, title = f"cap-{slugs[chapter]}", chapter
        elif topic["unit_id"] is not None:
            key, title = f"cap-unita-{topic['unit_id']}", f"Unità · {topic['unit_title'] or topic['unit_id']}"
        else:
            key, title = "cap-corso", "Argomenti del corso"
        group = WorkItem(prefix + key, kind, 0, title)
        item = WorkItem(prefix + str(topic["id"]), kind, 0, topic["name"], topic["id"])
        groups[item.topic_id] = group
        # Somma le quote dei temi piccoli prima dell'arrotondamento a cinque minuti.
        weights[group if sizing_units * topic["gap"] < 3 * total_gap else item] += topic["gap"]

    shares = _weighted_units(sizing_units, list(weights.values()))
    candidates = [replace(item, minutes=share * 5) for item, share in zip(weights, shares, strict=True)]
    parts = _allocate_parts(candidates, units, ids)
    chapter_sizes = {item.id: item.minutes for item in candidates if item.topic_id is None}
    completed_bases = {key.rsplit(":", 1)[0] if key.count(":") == 3 else key for key in ids}

    def small_parts(items):
        small = defaultdict(list)
        for part in items:
            if part.minutes < 15 and part.topic_id is not None and f"{prefix}{part.topic_id}" not in completed_bases:
                small[groups[part.topic_id]].append(part)
        return small

    small = small_parts(parts)
    # Ricostruisce le parti di un capitolo accorpato solo dopo la riduzione del budget.
    regrouped = {group: grouped_parts for group, grouped_parts in small.items()
                 if group.id in completed_bases and group.id not in chapter_sizes}
    if regrouped:
        topic_minutes = Counter()
        for part in parts:
            topic_minutes[part.topic_id] += part.minutes
        candidates = [candidate for candidate in candidates if not (
            groups.get(candidate.topic_id) in regrouped and topic_minutes[candidate.topic_id] < 15
            and candidate.id not in completed_bases
        )]
        candidates.extend(replace(group, minutes=sum(part.minutes for part in grouped_parts))
                          for group, grouped_parts in regrouped.items())
        parts = _allocate_parts(candidates, units, ids)
        small = small_parts(parts)

    for group, grouped_parts in small.items():
        if group.id in completed_bases:
            continue
        existing = [part for part in parts if part.id == group.id or part.id.startswith(f"{group.id}:")]
        minutes = sum(part.minutes for part in existing)
        limit = 90 * ceil(chapter_sizes[group.id] / 90) if group.id in chapter_sizes else units * 5
        combined = set(existing)
        for part in grouped_parts:
            if minutes + part.minutes <= limit:
                combined.add(part)
                minutes += part.minutes
        if len(combined) > len(existing):
            parts = [part for part in parts if part not in combined]
            parts.extend(_split(replace(group, minutes=minutes)))
    return parts


def _allocate_parts(candidates: list[WorkItem], units: int, done: set[str]) -> list[WorkItem]:
    remaining = [[part for part in _split(candidate) if part.id not in done] for candidate in candidates]
    remaining = [parts for parts in remaining if parts]
    limits = [18 * len(parts) for parts in remaining]
    weights = [sum(part.minutes for part in parts) for parts in remaining]
    shares = [0] * len(remaining)
    pending = list(range(len(remaining)))
    units = min(units, sum(limits))
    while units and pending:
        overflow = 0
        for index, share in zip(pending, _weighted_units(units, [weights[i] for i in pending]), strict=True):
            accepted = min(share, limits[index] - shares[index])
            shares[index] += accepted
            overflow += share - accepted
        pending = [index for index in pending if shares[index] < limits[index]]
        units = overflow
    output = []
    for parts, share in zip(remaining, shares, strict=True):
        count = ceil(share / 18)
        if count:
            per_part, extra = divmod(share, count)
            output.extend(replace(part, minutes=5 * (per_part + (index < extra)))
                          for index, part in enumerate(parts[:count]))
    return output


def _lesson_estimate(row: dict, today: date, stage: str) -> tuple[str, float]:
    title, minutes = row["title"], 25
    if row["json_path"]:
        try:
            lesson = json.loads(uni_path(row["json_path"]).read_text(encoding="utf-8"))
            minutes = guided.estimated_minutes(lesson)
            title = lesson.get("titolo") or title
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            pass
    if row["day"] <= today and row["duration"] and isfinite(row["duration"]) and row["duration"] > 0:
        fraction = 0.6 if stage == "arretrato" else 0.5
        minutes = min(minutes, row["duration"] * fraction / 60)
    return title, minutes


def _guided_items(lessons: list[dict], topics: list[dict], stage: str, today: date,
                  exam_day: date | None, units: int, initial_units: int,
                  done: set[str]) -> tuple[list[WorkItem], set[int], int]:
    available = []
    scores = defaultdict(float)
    for topic in topics:
        scores[topic["lecture_id"]] = max(scores[topic["lecture_id"]], topic["gap"])
    covered = set()
    for row in lessons:
        if not row["guided"]:
            continue
        lid = row["id"]
        item_id = f"guidata:{lid}"
        earliest = row["day"] or date.fromisoformat((row["created_at"] or today.isoformat())[:10])
        if exam_day is None or earliest <= exam_day:
            available.append((row, item_id, earliest))
    available.sort(key=lambda entry: (-scores[entry[0]["id"]], entry[2], entry[0]["id"]))
    output = []
    initial_guided_units = 0
    for row, item_id, earliest in available:
        if item_id in done:
            covered.add(row["id"])
        if units == 0 and initial_units == 0:
            continue
        title, minutes = _lesson_estimate(dict(row, day=earliest), today, stage)
        # Arrotonda per difetto per rispettare il tetto della durata registrata.
        candidate = WorkItem(item_id, "guidata", max(0, floor(minutes / 5)) * 5, title, lesson_day=earliest)
        parts = _split(candidate)
        for part in parts:
            initial_share = min(initial_units, part.minutes // 5)
            initial_units -= initial_share
            initial_guided_units += initial_share
            share = min(units, part.minutes // 5)
            if share and part.id not in done:
                output.append(replace(part, minutes=share * 5))
                covered.add(row["id"])
                units -= share
    return output, covered, initial_guided_units


def _allocations(course: dict, exams: list[dict], today: date, remaining: float, initial: float, lessons: list[dict],
                 topics: list[dict], states: list[dict], done: set[str], covered_topics: set[int],
                 test_scores: dict[int, float]) -> list[WorkItem]:
    cid = course["id"]
    exam_day = date.fromisoformat(exams[0]["date"]) if exams else None
    mastery = topic_mastery(states, datetime.combine(exam_day or today, time.min).astimezone())
    for topic in topics:
        topic["mastery"] = mastery.get(topic["id"], {}).get("m", 0)
        topic["gap"] = topic["weight"] * (1 - topic["mastery"])

    def simulation_items(minutes: float):
        for exam in exams or [None]:
            key = f"simulazione:{cid}:{exam['id'] if exam else 0}"
            duration = 30 if exam and exam["kind"].casefold() in {"orale", "oral"} else 60
            day = date.fromisoformat(exam["date"]) if exam else None
            keys = [key, f"{key}:2", f"{key}:3"] if minutes > 60 * 60 else [key, f"{key}:2"]
            yield from (WorkItem(part, "simulazione", duration, exam_day=day) for part in keys)

    simulations = [item for item in simulation_items(remaining) if item.id not in done]
    units = _round_units(max(0, remaining - sum(item.minutes for item in simulations)))
    theory_units = _round_units(units * 5 * 0.4)
    initial_units = _round_units(max(0, initial - sum(item.minutes for item in simulation_items(initial))))
    initial_theory_units = _round_units(initial_units * 5 * 0.4)
    guided_items, covered, initial_guided_units = _guided_items(
        lessons, topics, course["stage"], today, exam_day, theory_units, initial_theory_units, done,
    )
    guided_units = sum(item.minutes for item in guided_items) // 5
    theory = _topic_items(
        cid, "teoria", theory_units - guided_units, topics,
        [t for t in topics if t["id"] not in covered_topics and t["lecture_id"] not in covered
         and t["mastery"] < 0.5 and t["gap"] > 0], done,
        initial_theory_units - initial_guided_units,
    )
    exercise_topics = [t for t in topics if t["mastery"] < 0.9 and t["gap"] > 0]
    exercise_candidates = [
        dict(t, gap=t["weight"] * (1 - max(t["mastery"], test_scores.get(t["id"], 0))))
        for t in exercise_topics
    ]
    exercise_units = units - theory_units
    if test_scores and exercise_topics:
        fraction = sum(t["gap"] for t in exercise_candidates) / sum(t["gap"] for t in exercise_topics)
        exercise_units = _round_units(5 * exercise_units * fraction)
    exercises = _topic_items(
        cid, "esercizi", exercise_units, topics,
        [t for t in exercise_candidates if t["gap"] > 0], done,
        initial_units - initial_theory_units,
    )
    return [*guided_items, *theory, *exercises, *simulations]


def calculate(db: Connection, today: date, courses: dict, exams: list[dict], states: dict[int, list[dict]],
              done: list) -> tuple[dict, dict[int, list[WorkItem]]]:
    declarations = {r["course_id"]: r for r in db.execute("SELECT * FROM course_workload")}
    lecture_courses = dict(db.execute("SELECT id, course_id FROM lectures"))
    credits = _credits(db, courses, declarations, lecture_courses, done)
    completed = {row["item_id"] for row in done}
    exams_by_course = defaultdict(list)
    for exam in exams:
        exams_by_course[exam["course_id"]].append(exam)
    results, allocations = [], {}
    total = 0
    for cid, course in courses.items():
        declaration = declarations.get(cid)
        cfu, confirmed = (declaration["cfu"], bool(declaration["cfu_confirmed"])) if declaration else _default_cfu(cid)
        prep = declaration["prep_percent"] if declaration else None
        declared = prep is not None
        prep_day = date.fromisoformat(declaration["prep_updated_at"][:10]) if declared and declaration["prep_updated_at"] else None
        notes_docs = coverage.documents(db, cid)
        notes_pages = coverage.pages_by_content(notes_docs)
        credited_pages = coverage.pages_by_content(notes_docs, prep_day) if prep_day else notes_pages
        notes_minutes = NOTES_MINUTES_PER_PAGE * sum(credited_pages.values())
        credits[cid] += notes_minutes
        coverage_entries = coverage.entries(db, cid)
        covered_topics = {entry["topic_id"] for entry in coverage_entries}
        notes_topics = {entry["topic_id"] for entry in coverage_entries if entry["source"] == "auto"}
        test_scores = {entry["topic_id"]: entry["score"] for entry in coverage_entries if entry["source"] == "test"}
        lessons = [dict(row, day=date.fromisoformat(row["date"][:10]) if row["date"] else None) for row in db.execute(
            """SELECT l.id, l.title, l.date, l.duration, a.id AS guided, a.json_path, a.created_at
               FROM lectures l LEFT JOIN ai_outputs a ON a.id=(
                   SELECT MAX(id) FROM ai_outputs WHERE kind=? AND target_id=l.id
               )
               WHERE l.course_id=? ORDER BY l.id""", (guided.KIND, cid),
        )]
        if prep is None:
            prep = _default_prep(course["stage"], today, [row["day"] for row in lessons])
        # Annuali con solo il parziale in questa sessione: si conta la parte d'esame, non tutto il corso.
        limit = declaration["session_cfu"] if declaration else None
        if limit and declaration["session_cfu_until"] and declaration["session_cfu_until"][:10] < today.isoformat():
            limit = None  # appello del parziale passato: si torna all'esame intero
        session_cfu = min(cfu, limit or cfu)
        budget = session_cfu * 19 * 60
        initial = budget * (1 - prep / 100)
        minimum = session_cfu * 2 * 60
        remaining = max(minimum, initial - credits[cid])
        topics = [dict(row) for row in db.execute(
            """SELECT t.id, t.name, t.weight, t.lecture_id, t.chapter, t.unit_id, u.title AS unit_title
               FROM study_topics t LEFT JOIN study_units u ON u.id=t.unit_id
               WHERE t.course_id=? AND t.hidden=0 ORDER BY t.id""", (cid,),
        )]
        course_exams = exams_by_course[cid]
        exam = course_exams[0] if course_exams else None
        items = allocations[cid] = _allocations(
            course, course_exams, today, remaining, max(minimum, initial), lessons, topics, states[cid], completed,
            covered_topics, test_scores,
        )
        minutes = Counter()
        for item in items:
            minutes[item.kind] += item.minutes
        total += remaining
        results.append({
            "course_id": cid, "nome": course_name(course), "esame": exam["date"] if exam else None,
            "cfu": cfu, "cfu_sessione": session_cfu, "cfu_confermati": confirmed, "prep": round(prep, 2), "prep_dichiarata": declared,
            "budget_h": budget / 60, "crediti_h": round(credits[cid] / 60, 2), "restante_h": round(remaining / 60, 2),
            "ripartizione": {label: round(minutes[kind] / 60, 2) for kind, label in BREAKDOWN.items()},
            "appunti": {"documenti": len(notes_pages), "pagine": sum(notes_pages.values()),
                        "argomenti_coperti": len(notes_topics), "crediti_h": round(notes_minutes / 60, 2)},
        })
    return {"courses": results, "total_h": round(total / 60, 2)}, allocations


def summary(today: date) -> dict:
    with session() as db:
        db.execute("BEGIN")
        courses = active_courses(db)
        exams = [exam for exam in calendar(db, today) if exam["course_id"] in courses]
        states = {cid: item_states(db, cid) for cid in courses}
        done = db.execute("SELECT item_id, minutes, done_at FROM plan_done").fetchall()
        return calculate(db, today, courses, exams, states, done)[0]
