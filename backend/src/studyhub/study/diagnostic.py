"""Test adattivo riprendibile, collegato alla banca, a FSRS e al carico."""
from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from datetime import date
from hashlib import sha256

from .. import brain_events
from ..ai.vision import check_data_urls
from ..db import session
from . import coverage, diagnostic_model as model, workload
from . import session as study_session

MAX_EXERCISES = 2
TITLE_STOPWORDS = {"del", "della", "delle", "dei", "degli", "dal", "con", "per", "nel", "nella", "una"}


class DiagnosticConflict(Exception):
    """Il client sta ancora mostrando una domanda o un risultato superato."""


def _title_parts(title: str) -> tuple[set[str], list[str]]:
    plain = unicodedata.normalize("NFKD", title)
    plain = "".join(char for char in plain if not unicodedata.combining(char))
    words = {word for word in re.findall(r"[^\W\d_]{3,}", plain.casefold()) if word not in TITLE_STOPWORDS}
    indices = re.findall(r"\d+|\b[IVXLCDM]+\b", plain)
    return words, indices


def _topics(db, course_id: int) -> list[dict]:
    credited = {entry["topic_id"] for entry in coverage.entries(db, course_id) if entry["source"] != "test"}
    topics = []
    for row in db.execute(
        """SELECT t.id, t.name, t.weight, t.chapter, t.unit_id, u.title AS unit_title
           FROM study_topics t LEFT JOIN study_units u ON u.id=t.unit_id
           WHERE t.course_id=? AND t.hidden=0
           ORDER BY t.chapter IS NULL, t.position IS NULL, t.position, t.id""", (course_id,),
    ):
        chapter = (row["chapter"] or "").strip()
        unit = row["unit_id"]
        title, indices = _title_parts(row["name"])
        duplicate = next((topic for topic in topics if title and indices == topic["indices"] and (
            (chapter and topic["chapter"] == chapter) or (unit is not None and unit in topic["units"])
        ) and len(title & topic["words"]) / len(title | topic["words"]) >= 0.8), None)
        weight = max(1, row["weight"])
        prior = 0.5 if row["id"] in credited else 0
        if duplicate:
            duplicate["aliases"].append(row["id"])
            duplicate["units"].add(unit)
            duplicate["weight"] = max(duplicate["weight"], weight)
            duplicate["prior"] = max(duplicate["prior"], prior)
            continue
        topics.append({
            "id": row["id"], "name": row["name"], "weight": weight, "prior": prior,
            "chapter": chapter or row["unit_title"] or "Argomenti del corso",
            "aliases": [row["id"]], "words": title, "indices": indices, "units": {unit},
        })
    for topic in topics:
        del topic["words"], topic["indices"], topic["units"]
    return topics


def _answers(db, run_id: int) -> list[dict]:
    return [dict(row) for row in db.execute(
        "SELECT * FROM diagnostic_answers WHERE run_id=? ORDER BY position", (run_id,),
    )]


def _evidence(answers: list[dict]) -> list[model.Evidence]:
    return [
        model.Evidence(row["topic_id"], row["difficulty"], row["guess"], row["score"])
        for row in answers if row["guess"] is not None
    ]


def _options(item: dict) -> list[str] | None:
    if item["kind"] == "esercizio":
        return None
    if item["kind"] == "vero_falso":
        return ["Falso", "Vero"]
    try:
        options = json.loads(item["options"] or "null")
    except (ValueError, TypeError):
        return None
    if isinstance(options, list) and len(options) >= 2 and all(isinstance(value, str) and value.strip() for value in options):
        return options
    return None


# Domande che rimandano a una slide, a una pagina o a un testo: senza quel materiale davanti non misurano la
# preparazione, quindi restano nello studio normale ma non entrano nel test.
CONTEXT_REFERENCE = re.compile(
    r"\b(?:a|alla|di|della|nella|in)\s+pagina\s+\d+|\bp(?:ag)?\.\s?\d+|\bslide\b|\blucid[oi]\b|\bdel\s+testo\b"
    r"|\bsecondo\s+quanto\s+presentato\b|\bpresentat[ao]\s+(?:a|in|nella)\s+lezione\b",
    re.IGNORECASE,
)


def _fair(item: dict) -> bool:
    """Esclude dal test le domande chiuse che si indovinano senza sapere la materia."""
    text = " ".join([item["prompt_md"], *(item["choices"] or [])])
    if CONTEXT_REFERENCE.search(text):
        return False
    if item["kind"] != "multipla":
        return True
    lengths = [len(choice.strip()) for choice in item["choices"]]
    right = lengths.pop(item["correct"])
    longest_wrong = max(lengths)
    # La giusta molto più lunga delle altre è un indizio che gonfia il punteggio.
    return not (right >= 1.5 * longest_wrong and right - longest_wrong >= 15)


def _prompt_key(row) -> tuple:
    return row["kind"], " ".join(row["prompt_md"].casefold().split())


def _items(db, course_id: int, topics: list[dict], answers: list[dict]) -> tuple[list[dict], list[dict]]:
    aliases = {tid: topic["id"] for topic in topics for tid in topic["aliases"]}
    attempted = {row["item_id"] for row in answers}
    written = db.execute(
        "SELECT 1 FROM exams WHERE course_id=? AND instr(lower(kind), 'scritto') > 0 LIMIT 1", (course_id,),
    ).fetchone()
    rows = db.execute(
        """SELECT i.* FROM study_items i JOIN study_topics t ON t.id=i.topic_id
           WHERE i.course_id=? AND t.course_id=i.course_id AND t.hidden=0 AND i.suspended=0
             AND i.kind IN ('multipla', 'vero_falso', 'esercizio') ORDER BY i.id""", (course_id,),
    ).fetchall()
    seen = {_prompt_key(row) for row in rows if row["id"] in attempted}
    closed, exercises = [], []
    for row in rows:
        if row["id"] in attempted or row["topic_id"] not in aliases or not row["prompt_md"].strip():
            continue
        key = _prompt_key(row)
        if key in seen:
            continue
        item = dict(row, group=aliases[row["topic_id"]], difficulty=max(1, min(3, row["difficulty"])))
        item["choices"] = _options(item)
        if item["kind"] == "esercizio":
            if written and item["answer_md"].strip():
                exercises.append(item)
        elif item["choices"] and item["correct"] in range(len(item["choices"])) and _fair(item):
            closed.append(item)
            seen.add(key)
    return closed, exercises


def _state(db, run, answers: list[dict]) -> tuple[dict, dict | None]:
    state = {
        "id": run["id"], "course_id": run["course_id"], "course_name": run["course_name"],
        "position": len(answers), "closed_answered": sum(row["guess"] is not None for row in answers),
        "max_questions": model.MAX_QUESTIONS, "question": None, "can_finish": False,
        "result": None, "preparation_applied": bool(run["preparation_applied"]),
    }
    if run["result"] is not None:
        state["result"] = json.loads(run["result"])
        return state, None

    topics = json.loads(run["topics"])
    closed, exercises = _items(db, run["course_id"], topics, answers)
    evidence = _evidence(answers)
    estimates, chapters = model.estimate(topics, evidence)
    item = model.select_question(closed, topics, evidence, estimates, chapters)
    if item is None:
        state["can_finish"] = bool(evidence)
        if evidence and len(answers) - len(evidence) < MAX_EXERCISES:
            seen = {row["topic_id"] for row in answers if row["guess"] is None}
            last_topic = answers[-1]["topic_id"]
            item = next((question for question in exercises if question["group"] not in seen | {last_topic}), None)
    if item:
        state["question"] = {
            "id": item["id"], "kind": item["kind"], "prompt_md": item["prompt_md"], "options": item["choices"],
        }
    return state, item


def _run(db, run_id: int):
    run = db.execute(
        """SELECT r.*, c.fullname AS course_name FROM diagnostic_runs r JOIN courses c ON c.id=r.course_id
           WHERE r.id=?""", (run_id,),
    ).fetchone()
    if run is None:
        raise LookupError("Test di livello non trovato")
    return run


def start(course_id: int, restart: bool = False) -> dict:
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        course = db.execute("SELECT id FROM courses WHERE id=?", (course_id,)).fetchone()
        if course is None:
            raise LookupError("Corso non trovato")
        previous = db.execute("SELECT id, finished_at FROM diagnostic_runs WHERE course_id=? ORDER BY id DESC LIMIT 1",
                              (course_id,)).fetchone()
        if previous is not None and (not restart or previous["finished_at"] is None):
            run_id = previous["id"]
        else:
            topics = _topics(db, course_id)
            questions, _ = _items(db, course_id, topics, [])
            if not questions:
                raise ValueError("Il corso non ha ancora domande chiuse utilizzabili")
            run_id = db.execute(
                "INSERT INTO diagnostic_runs (course_id, topics, started_at) VALUES (?, ?, ?)",
                (course_id, json.dumps(topics, ensure_ascii=False), study_session._now()),
            ).lastrowid
        return _state(db, _run(db, run_id), _answers(db, run_id))[0]


def next_question(run_id: int) -> dict:
    with session() as db:
        db.execute("BEGIN")
        return _state(db, _run(db, run_id), _answers(db, run_id))[0]


def _submission(db, run_id: int, body: dict, fingerprint: str):
    run = _run(db, run_id)
    answers = _answers(db, run_id)
    position = body["position"]
    if position < len(answers):
        saved = answers[position]
        if saved["fingerprint"] != fingerprint:
            raise DiagnosticConflict("La domanda ha già una risposta")
        return run, None, saved
    if run["finished_at"] or position != len(answers):
        raise DiagnosticConflict("Ricarica il test per riprendere dalla domanda corrente")
    _, item = _state(db, run, answers)
    if item is None or item["id"] != body["item_id"]:
        raise DiagnosticConflict("La domanda è cambiata. Ricarica il test")
    return run, item, None


def _grade(item: dict, body: dict, course_name: str):
    text = (body.get("text") or "").strip()
    images = body.get("images") or []
    choice = body.get("choice")
    unknown = body.get("unknown", False)
    if item["kind"] == "esercizio":
        if choice is not None or unknown or not (text or images):
            raise ValueError("Inserisci lo svolgimento o allega una foto")
        if images:
            check_data_urls(images)
            score, feedback, _ = study_session._grade_photo(item, text, images, course_name)
            given = f"{text}\n[foto: {len(images)}]".strip()
        else:
            score, feedback, _ = study_session._grade_ai(item, text)
            given = text
        return score, None, given, feedback, "ai"
    if text or images or (unknown and choice is not None) or (not unknown and choice not in range(len(item["choices"]))):
        raise ValueError("Scegli una risposta oppure «Non lo so»")
    score = float(not unknown and choice == item["correct"])
    return score, 0.0 if unknown else 1 / len(item["choices"]), "Non lo so" if unknown else str(choice), None, "auto"


def answer(run_id: int, body: dict) -> dict:
    fingerprint = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    with session() as db:
        db.execute("BEGIN")
        run, item, saved = _submission(db, run_id, body, fingerprint)
    if saved is not None:
        return {"score": saved["score"], "feedback_md": saved["feedback"]}

    score, guess, given, feedback, graded_by = _grade(item, body, run["course_name"])
    # La correzione di uno svolgimento può richiedere tempo. Controlla di nuovo sotto il lock di scrittura.
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        _, current, saved = _submission(db, run_id, body, fingerprint)
        if saved is not None:
            return {"score": saved["score"], "feedback_md": saved["feedback"]}
        grading_fields = ("kind", "prompt_md", "options", "correct", "answer_md", "rubric", "difficulty", "group")
        if any(current[key] != item[key] for key in grading_fields):
            raise DiagnosticConflict("La domanda è cambiata. Ricarica il test")
        study_session.record_attempt(db, current, score, body.get("confidence"), given, feedback, graded_by)
        db.execute(
            """INSERT INTO diagnostic_answers (run_id, position, item_id, topic_id, difficulty, guess, score,
               fingerprint, feedback) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, body["position"], item["id"], item["group"], item["difficulty"], guess, score, fingerprint, feedback),
        )
    return {"score": score, "feedback_md": feedback}


def _result(db, run, answers: list[dict]) -> dict:
    visible = {row[0] for row in db.execute("SELECT id FROM study_topics WHERE course_id=? AND hidden=0",
                                            (run["course_id"],))}
    topics = []
    for topic in json.loads(run["topics"]):
        active = [tid for tid in topic["aliases"] if tid in visible]
        if active:
            topics.append(dict(topic, aliases=active))
    topic_ids = {topic["id"] for topic in topics}
    evidence = [answer for answer in _evidence(answers) if answer.topic_id in topic_ids]
    estimates, chapters = model.estimate(topics, evidence)
    measured = {answer.topic_id for answer in evidence}
    groups = defaultdict(list)
    day = date.today().isoformat()
    db.execute("""DELETE FROM topic_coverage_test WHERE topic_id IN (
                      SELECT id FROM study_topics WHERE course_id=?
                  )""", (run["course_id"],))
    for topic in topics:
        topic_id = topic["id"]
        p = estimates[topic_id].probability
        if topic_id not in measured:
            status = "non_misurato"
        elif p >= 0.8:
            status = "padroneggiato"
        elif p >= 0.5:
            status = "ripassare"
        else:
            status = "studiare"
        groups[topic["chapter"]].append({
            "id": topic["aliases"][0], "name": topic["name"], "status": status, "percent": round(100 * p),
        })
        if status == "padroneggiato":
            db.executemany("INSERT INTO topic_coverage_test (topic_id, covered_on, score) VALUES (?, ?, ?)",
                           [(tid, day, p) for tid in topic["aliases"]])
    return {
        **model.course_readiness(chapters).public(), "measured": len(measured), "total": len(topics),
        "chapters": [
            {"name": name, **estimate.public(), "topics": groups[name]} for name, estimate in chapters.items()
        ],
        "exercises": [{"score": row["score"], "feedback_md": row["feedback"]} for row in answers if row["guess"] is None],
    }


def finish(run_id: int, apply_preparation: bool = False) -> dict:
    changed = False
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        run = _run(db, run_id)
        answers = _answers(db, run_id)
        snapshot, _ = _state(db, run, answers)
        if run["result"] is None:
            if not snapshot["can_finish"]:
                raise DiagnosticConflict("Completa prima le domande chiuse")
            result = _result(db, run, answers)
            db.execute("UPDATE diagnostic_runs SET finished_at=?, result=? WHERE id=?",
                       (study_session._now(), json.dumps(result, ensure_ascii=False), run_id))
            changed = True
        else:
            result = snapshot["result"]
        if apply_preparation and not run["preparation_applied"]:
            newer = db.execute("SELECT 1 FROM diagnostic_runs WHERE course_id=? AND id>? AND finished_at IS NOT NULL",
                               (run["course_id"], run_id)).fetchone()
            if newer:
                raise DiagnosticConflict("Per questo corso è disponibile un risultato più recente")
            workload.save_declaration(db, run["course_id"], None, result["percent"])
            db.execute("UPDATE diagnostic_runs SET preparation_applied=1 WHERE id=?", (run_id,))
            changed = True
        state = _state(db, _run(db, run_id), answers)[0]
    if changed:
        brain_events.send("studyhub.carico_aggiornato", {"course_id": run["course_id"]})
    return state
