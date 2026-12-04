"""Sessione di studio guidata: una "missione" a tempo costruita in locale (nessuna chiamata AI).

Composizione, pensata per non annoiarsi ma studiare sul serio. Si va IN ORDINE: dalle prime cose
viste nel corso alle ultime, sia per il ripasso sia per gli argomenti nuovi.
  1. ripasso di ciò che sta per sfuggire (domande FSRS scadute), intercalato a
  2. rinforzo dei punti deboli (risposte sbagliate, argomenti fragili, domande mai viste di argomenti iniziati);
  3. argomenti nuovi in ordine di lezione: prima la scheda, poi subito domande dal facile al difficile;
  4. il "boss" finale: un esercizio da esame sugli argomenti della sessione.
Ogni domanda chiede prima quanto sei sicuro (calibrazione), poi si corregge. Le sbagliate tornano
in fondo alla sessione. La correzione delle risposte scritte la fa l'AI con i criteri della domanda;
in alternativa ti autovaluti sui criteri, ma l'autovalutazione vale al massimo 0,85.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from fsrs import Card, Rating

from ..ai.claude_runner import ClaudeError, RateLimited
from ..ai.llm import run_json, run_json_content
from ..ai.privacy import scope
from ..ai.vision import MAX_PHOTOS_PER_ANSWER, PDF_DATA_PREFIX, check_data_urls, photo_notice, prepare_images
from ..db import session
from .flashcards import _iso, scheduler
from .mastery import KIND_WEIGHT, item_states, overview, topic_mastery

SECONDS = {"vero_falso": 45, "multipla": 60, "richiamo": 75, "aperta": 240, "esercizio": 480}
SCHEDA_S = 480          # lezione interattiva di un argomento nuovo (circa 8 minuti)
SELF_CAP = 0.85
SESSION_MAX_AGE = timedelta(hours=12)


class SessionClosed(ValueError):
    """La sessione è già terminata."""

GRADE_SYSTEM = """Sei l'esaminatore di un corso universitario di Ingegneria. Correggi UNA risposta dello studente
confrontandola con la soluzione e i criteri. Sii giusto ma esigente come all'esame: una risposta vaga, senza
passaggi o con un errore concettuale non è corretta anche se "ci assomiglia". Accetta notazioni diverse se
equivalenti (es. formule scritte in testo semplice). Punteggio da 0 a 1 (frazioni ammesse).
feedback_md: 1-3 frasi, in italiano, su cosa è giusto e cosa manca o è sbagliato, rivolgendoti allo studente con il tu."""

GRADE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["punteggio", "feedback_md", "criteri_ok"],
    "properties": {"punteggio": {"type": "number"}, "feedback_md": {"type": "string"},
                   "criteri_ok": {"type": "array", "items": {"type": "boolean"},
                                  "description": "un valore per ciascun criterio, nell'ordine"}},
}


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _public(it: dict) -> dict:
    """La domanda senza soluzione, per mostrarla prima della risposta."""
    out = {k: it[k] for k in ("id", "kind", "difficulty", "prompt_md", "topic_id", "doc_id", "page", "lecture_id", "t_start")}
    out["options"] = json.loads(it["options"]) if it.get("options") else None
    out["n_criteria"] = len(json.loads(it["rubric"] or "[]"))
    return out


def _public_entry(entry: dict, item: dict | None = None) -> dict:
    public = {k: v for k, v in entry.items() if k != "_answer"}
    public["done"] = bool(entry.get("done"))
    if item is not None:
        public["question"] = _public(item)
    return public


def build_queue(course_id: int, minutes: int, focus_topic: int | None = None) -> tuple[list[dict], dict]:
    now = datetime.now(timezone.utc)
    with session() as db:
        items = item_states(db, course_id)
        topics = {r["id"]: dict(r) for r in db.execute(
            """SELECT id, name, weight, day FROM study_topics WHERE course_id=? AND hidden=0
               ORDER BY COALESCE(position, 1000000), day, id""", (course_id,))}
        learned = {r[0] for r in db.execute(
            "SELECT topic_id FROM study_lessons WHERE completed_at IS NOT NULL")}
    if focus_topic:
        items = [it for it in items if it["topic_id"] == focus_topic]
    mast = topic_mastery(items, now)
    budget = minutes * 60
    by_topic: dict[int, list[dict]] = {}
    for it in items:
        by_topic.setdefault(it["topic_id"], []).append(it)
    now_s = now.replace(microsecond=0).isoformat()

    order = {tid: n for n, tid in enumerate(topics)}  # posizione cronologica dell'argomento nel corso
    due = sorted((it for it in items if it["due"] and it["due"] <= now_s),
                 key=lambda it: (order[it["topic_id"]], it["due"]))
    started = {tid for tid, ts in by_topic.items() if any(it["attempts"] for it in ts)}
    weak = sorted((it for it in items if it not in due and it["topic_id"] in started
                   and (it["attempts"] == 0 or (it["last_score"] or 0) < 0.7)),
                  key=lambda it: (order[it["topic_id"]], it["attempts"] > 0, it["difficulty"]))
    fresh = [tid for tid in topics if tid in by_topic and tid not in started]

    queue, used, spent = [], set(), 0

    def add_item(it: dict) -> bool:
        nonlocal spent
        cost = SECONDS.get(it["kind"], 90)
        if it["id"] in used or spent + cost > budget:
            return False
        queue.append({"t": "domanda", "item": it["id"]})
        used.add(it["id"])
        spent += cost
        return True

    def add_topic(tid: int) -> None:
        nonlocal spent
        if spent + SCHEDA_S + 120 > budget:
            return
        if tid not in learned:  # lezione interattiva già fatta: si passa subito alle domande
            queue.append({"t": "scheda", "topic": tid})
            spent += SCHEDA_S
        ts = sorted(by_topic[tid], key=lambda it: (it["difficulty"], KIND_WEIGHT.get(it["kind"], 1)))
        easy = [it for it in ts if it["kind"] in ("richiamo", "vero_falso", "multipla")][:2]
        hard = [it for it in ts if it["kind"] in ("aperta", "esercizio")][:1]
        for it in easy + hard:
            add_item(it)

    # Ripasso e rinforzo si alternano; ogni 4 domande entra un argomento nuovo finché c'è tempo.
    review_share = 0.65 if fresh else 1.0
    mixed = sorted(due + weak, key=lambda it: order[it["topic_id"]])
    n_since_new = 0
    for it in mixed:
        if spent > budget * review_share:
            break
        if add_item(it):
            n_since_new += 1
        if fresh and n_since_new >= 4:
            add_topic(fresh.pop(0))
            n_since_new = 0
    while fresh and spent + SCHEDA_S + 120 <= budget * 0.92:
        add_topic(fresh.pop(0))
    # Boss: l'esercizio più difficile non ancora usato tra gli argomenti toccati oggi.
    touched = {it["topic_id"] for it in items if it["id"] in used} | {e["topic"] for e in queue if e["t"] == "scheda"}
    boss = sorted((it for it in items if it["topic_id"] in touched and it["id"] not in used
                   and it["kind"] in ("esercizio", "aperta")), key=lambda it: (-it["difficulty"], it["attempts"]))
    if boss:
        queue.append({"t": "domanda", "item": boss[0]["id"], "boss": True})
        used.add(boss[0]["id"])
    # Tempo avanzato (pochi argomenti nuovi): altre domande ancora mai provate.
    for it in sorted(items, key=lambda it: (order[it["topic_id"]], it["attempts"] > 0, it["difficulty"])):
        if spent >= budget * 0.9:
            break
        add_item(it)
    snapshot = {str(tid): round(m["m"], 3) for tid, m in mast.items()}
    return queue, snapshot


def start(course_id: int, minutes: int = 45, focus_topic: int | None = None, block_id: str | None = None) -> dict:
    minutes = max(10, min(minutes, 120))
    queue, snapshot = build_queue(course_id, minutes, focus_topic)
    if not queue:
        raise ValueError("Nessuna domanda pronta: analizza prima il materiale del corso.")
    ready = overview(course_id)["ready_exam"]
    with session() as db:
        sid = db.execute("""INSERT INTO study_sessions
                            (course_id, started_at, minutes, focus_topic, queue, ready_before, block_id)
                            VALUES (?,?,?,?,?,?,?)""",
                         (course_id, _now(), minutes, focus_topic,
                          json.dumps({"entries": queue, "snapshot": snapshot}), ready, block_id)).lastrowid
    from .lesson import request  # le lezioni degli argomenti nuovi di questa sessione, se non sono già pronte
    request([e["topic"] for e in queue if e["t"] == "scheda"])
    return get(sid)


def _entry(q: dict, idx: int) -> dict:
    """La voce `idx` della coda. Un indice fuori range (o negativo: Python lo leggerebbe dalla fine) è un errore."""
    if not 0 <= idx < len(q["entries"]):
        raise ValueError("Domanda inesistente in questa sessione.")
    return q["entries"][idx]


def _load(db, sid: int) -> tuple[dict, dict]:
    row = db.execute("SELECT * FROM study_sessions WHERE id=?", (sid,)).fetchone()
    if not row:
        raise KeyError(sid)
    return dict(row), json.loads(row["queue"])


def get_open(course_id: int) -> dict:
    with session() as db:
        db.execute("BEGIN")
        row = db.execute(
            """SELECT id FROM study_sessions WHERE course_id=? AND ended_at IS NULL
               ORDER BY started_at DESC, id DESC LIMIT 1""", (course_id,),
        ).fetchone()
        if row is None:
            raise KeyError(course_id)
        return _get(db, row["id"])


def abandon(sid: int) -> dict:
    with session() as db:
        db.execute("UPDATE study_sessions SET ended_at=?, status='abbandonata' WHERE id=? AND ended_at IS NULL",
                   (_now(), sid))
        return _get(db, sid)


def abandon_expired() -> int:
    cutoff = (_utc_now() - SESSION_MAX_AGE).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    with session() as db:
        db.execute("PRAGMA busy_timeout=250")
        return db.execute(
            """UPDATE study_sessions SET ended_at=?, status='abbandonata'
               WHERE ended_at IS NULL AND started_at < ?""", (_now(), cutoff),
        ).rowcount


def get(sid: int) -> dict:
    with session() as db:
        return _get(db, sid)


def _get(db, sid: int) -> dict:
    s, q = _load(db, sid)
    item_ids = [e["item"] for e in q["entries"] if e["t"] == "domanda"]
    lesson_ids = {e["topic"] for e in q["entries"] if e["t"] == "scheda"}
    items = {r["id"]: dict(r) for r in db.execute(
        f"SELECT * FROM study_items WHERE id IN ({','.join('?' * len(item_ids)) or 'NULL'})", item_ids)}
    topic_ids = lesson_ids | {it["topic_id"] for it in items.values()}
    topics = {r["id"]: dict(r) for r in db.execute(
        f"SELECT id, name, weight, summary_md, lecture_id, t_start, doc_id, page FROM study_topics "
        f"WHERE id IN ({','.join('?' * len(topic_ids)) or 'NULL'})", list(topic_ids))}
    learned = {r[0] for r in db.execute(
        f"SELECT topic_id FROM study_lessons WHERE completed_at IS NOT NULL "
        f"AND topic_id IN ({','.join('?' * len(lesson_ids)) or 'NULL'})", list(lesson_ids))}
    errors = [dict(r) for r in db.execute(
        """SELECT a.id AS attempt_id, a.item_id, a.score, i.prompt_md
           FROM study_attempts a JOIN study_items i ON i.id=a.item_id
           WHERE a.session_id=? AND a.score < 0.5 ORDER BY a.id""", (sid,))]
    entries = []
    for e in q["entries"]:
        item = items.get(e.get("item"))
        x = _public_entry(e, item)
        if e["t"] == "domanda" and item is None:
            # Una nuova preparazione può aver sostituito una domanda prima del tentativo.
            x.update(done=True, unavailable=True)
        if e["t"] == "scheda" and e["topic"] in learned:
            x["done"] = True
        entries.append(x)
    resume_index = None
    phase = s["status"]
    if not s["ended_at"]:
        resume_index = next((idx for idx, e in enumerate(entries) if not e["done"]), None)
        phase = "completata"  # coda finita, in attesa del riepilogo
        if resume_index is not None:
            entry = entries[resume_index]
            phase = "rivelata" if entry.get("revealed") else entry["t"]
    return {"id": sid, "course_id": s["course_id"], "minutes": s["minutes"], "started_at": s["started_at"],
            "ended_at": s["ended_at"], "status": s["status"], "xp": s["xp"], "entries": entries, "topics": topics,
            "resume_index": resume_index, "phase": phase, "errors": errors}


def _require_open(s: dict) -> None:
    if s["ended_at"] is not None:
        raise SessionClosed("La sessione è già terminata.")


def seen(sid: int, idx: int) -> dict:
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        s, q = _load(db, sid)
        entry = _entry(q, idx)
        if entry["t"] != "scheda":
            raise ValueError("Non è una scheda.")
        if not entry.get("done"):
            _require_open(s)
            entry["done"] = True
            db.execute("UPDATE study_sessions SET queue=? WHERE id=?", (json.dumps(q), sid))
    return {"ok": True, "done": True}


def _rating(score: float, confidence: int | None) -> Rating:
    if score < 0.5:
        return Rating.Again
    if score < 0.85 or confidence == 1:
        return Rating.Hard  # giusta ma tirata a indovinare o incompleta: non è ancora saputa
    return Rating.Good


def record_attempt(db, it: dict, score: float, confidence: int | None, given: str | None,
                   feedback: str | None, graded_by: str, *, session_id: int | None = None,
                   seconds: float | None = None, review_seconds: float | None = None) -> tuple[int, str]:
    fsrs = it["fsrs"]
    card, _ = scheduler.review_card(Card.from_json(fsrs) if fsrs else Card(), _rating(score, confidence))
    next_due = _iso(card.due)
    db.execute("UPDATE study_items SET fsrs=?, due=? WHERE id=?", (card.to_json(), next_due, it["id"]))
    attempt_id = db.execute(
        """INSERT INTO study_attempts (item_id, session_id, score, confidence, answer, feedback_md, graded_by,
           seconds, review_seconds, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (it["id"], session_id, score, confidence, given, feedback, graded_by, seconds, review_seconds, _now()),
    ).lastrowid
    return attempt_id, next_due


def _grade_ai(it: dict, answer: str) -> tuple[float, str, list]:
    rubric = json.loads(it["rubric"] or "[]")
    text = (f"Domanda ({it['kind']}):\n{it['prompt_md']}\n\nSoluzione di riferimento:\n{it['answer_md']}\n\n"
            + ("Criteri:\n" + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(rubric)) + "\n\n" if rubric else "")
            + f"Risposta dello studente:\n{answer}")
    with scope(kind="exam_answers", private=True):
        try:
            res = run_json(GRADE_SYSTEM, text, GRADE_SCHEMA, quality="veloce")
        except RateLimited:
            raise
        except ClaudeError as error:
            raise ClaudeError("La correzione AI non è disponibile. Riprova tra poco o usa l'autovalutazione.") from error
    return _parse_grade(res.data)


def _parse_grade(d) -> tuple[float, str, list]:
    if not isinstance(d, dict):
        raise ClaudeError("Il modello ha restituito una correzione non valida.")
    try:
        score = float(d.get("punteggio"))
    except (TypeError, ValueError):
        raise ClaudeError("Il modello ha restituito una correzione senza punteggio valido.")
    if score != score:  # NaN
        raise ClaudeError("Il modello ha restituito una correzione senza punteggio valido.")
    feedback = d.get("feedback_md")
    feedback = feedback if isinstance(feedback, str) else ""
    crit = d.get("criteri_ok")
    crit = [bool(c) for c in crit] if isinstance(crit, list) else []
    return max(0.0, min(1.0, score)), feedback, crit


PHOTO_GRADE_SYSTEM = GRADE_SYSTEM + """
La risposta può essere (anche solo) una FOTO dello svolgimento a mano: leggila con attenzione; se una foto non ti è
visibile NON inventarne il contenuto e dillo nel feedback."""


def _grade_photo(it: dict, text: str, images: list[str], course: str | None) -> tuple[float, str, list]:
    """Correzione di uno svolgimento fotografato: stesso schema e stesso percorso LLM (run_json_content) dell'esame."""
    rubric = json.loads(it["rubric"] or "[]")
    allegate = images[:MAX_PHOTOS_PER_ANSWER]
    pronte, escluse = prepare_images(allegate)
    if not pronte:
        raise ValueError("Nessuna foto valida: riprova con un'immagine più nitida.")
    crit = ("Criteri:\n" + "\n".join(f"{i + 1}. {c}" for i, c in enumerate(rubric)) + "\n\n") if rubric else ""
    head = ((f"Corso: {course}\n" if course else "")
            + f"Domanda ({it['kind']}):\n{it['prompt_md']}\n\nSoluzione di riferimento:\n{it['answer_md']}\n\n{crit}"
            + f"Risposta dello studente (testo): {text or '(nessun testo)'}\nFoto dello svolgimento allegate: {len(pronte)}.")
    with scope(kind="exam_answers", private=True):
        res = run_json_content(PHOTO_GRADE_SYSTEM, [{"type": "text", "text": head}, *pronte,
                                                   {"type": "text", "text": "\nCorreggi secondo lo schema."}],
                               GRADE_SCHEMA, quality="veloce")
    read = getattr(res, "images_sent", 0)
    if not read:  # nessun modello con vista: giudicare solo dal testo sarebbe ingiusto, e non va spacciato per lettura
        raise ClaudeError("Le foto non sono state lette: nessun modello con vista è disponibile ora. Riprova più tardi "
                          "o scrivi la risposta.")
    score, feedback, crit = _parse_grade(res.data)
    unit = "pagine o foto" if any(url.startswith(PDF_DATA_PREFIX) for url in allegate) else "foto"
    notice = photo_notice(len(pronte) + escluse, len(pronte), read, unit=unit)["avviso"]
    return score, (f"**{notice}**\n\n{feedback}" if notice else feedback), crit


def _source(db, it: dict) -> dict:
    lec = db.execute("SELECT title FROM lectures WHERE id=?", (it["lecture_id"],)).fetchone() if it["lecture_id"] else None
    doc = db.execute("SELECT path FROM documents WHERE id=?", (it["doc_id"],)).fetchone() if it["doc_id"] else None
    return {"lecture_id": it["lecture_id"], "lecture": lec[0] if lec else None, "t_start": it["t_start"],
            "doc_id": it["doc_id"], "doc": doc[0].rsplit("/", 1)[-1] if doc else None, "page": it["page"]}


def _question(db, item_id: int) -> dict:
    row = db.execute("SELECT * FROM study_items WHERE id=?", (item_id,)).fetchone()
    if row is None:
        raise ValueError("Questa domanda non è più disponibile.")
    return dict(row)


def reveal(sid: int, idx: int, confidence: int | None = None, seconds: float | None = None) -> dict:
    """Soluzione e criteri subito dopo aver risposto (la correzione AI arriva qualche secondo dopo).
    Da qui in poi la risposta a quella domanda non si può più cambiare."""
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        s, q = _load(db, sid)
        entry = _entry(q, idx)
        if entry["t"] != "domanda":
            raise ValueError("Non è una domanda.")
        if not entry.get("revealed"):
            _require_open(s)
            entry.update(revealed=True, revealed_at=_utc_now().isoformat(timespec="milliseconds"))
            if confidence is not None:
                entry["confidence"] = confidence
            if seconds is not None:
                entry["seconds"] = seconds
            db.execute("UPDATE study_sessions SET queue=? WHERE id=?", (json.dumps(q), sid))
        it = _question(db, entry["item"])
        src = _source(db, it)
    return {"answer_md": it["answer_md"], "rubric": json.loads(it["rubric"] or "[]"), "source": src,
            "confidence": entry.get("confidence"), "revealed_at": entry.get("revealed_at")}


def _saved_answer(entry: dict, fingerprint: str) -> dict | None:
    if entry["t"] != "domanda":
        raise ValueError("Non è una domanda.")
    if not entry.get("done"):
        return None
    saved = entry.get("_answer")
    if saved and saved["fingerprint"] == fingerprint:
        return saved["result"]
    raise ValueError("Questa domanda è già stata corretta.")


def _answer_times(entry: dict, total: float | None, submitted_at: datetime,
                  graded_by: str) -> tuple[float | None, float | None]:
    resolution = entry.get("seconds")
    revealed_at = entry.get("revealed_at")
    if graded_by != "io" or revealed_at is None:
        return resolution if resolution is not None else total, None
    elapsed = max(0.0, (submitted_at - datetime.fromisoformat(revealed_at)).total_seconds())
    if resolution is not None:
        return resolution, elapsed if total is None else max(0.0, total - resolution)
    if total is None:
        return None, elapsed
    review = min(total, elapsed)
    return total - review, review


def answer(sid: int, idx: int, payload: dict) -> dict:
    """payload: choice (multipla/vero_falso) | text | self_criteria (lista di bool) | self_score;
    confidence 1-3; seconds."""
    submitted_at = _utc_now()
    answer_fields = ("choice", "text", "images", "self_criteria", "self_score", "confidence")
    submitted = json.dumps([payload.get(key) for key in answer_fields], ensure_ascii=True)
    fingerprint = sha256(submitted.encode()).hexdigest()
    with session() as db:
        s, q = _load(db, sid)
        entry = _entry(q, idx)
        if (saved := _saved_answer(entry, fingerprint)) is not None:
            return saved
        _require_open(s)
        it = _question(db, entry["item"])
    rubric = json.loads(it["rubric"] or "[]")
    feedback, crit_ok, graded_by = None, [], "auto"
    if it["kind"] in ("multipla", "vero_falso"):
        choice = payload.get("choice")
        score = 1.0 if choice is not None and int(choice) == it["correct"] else 0.0
        given = str(choice)
    elif payload.get("images"):  # foto dello svolgimento: stesso esito, stessa padronanza di una risposta scritta
        images = payload["images"]
        # `images` deve essere una lista di stringhe (data URL). Una stringa singola, un dict o un None
        # farebbero fallire prepare_image su singoli caratteri o elementi → 400 pulito invece di un crash.
        if not isinstance(images, list) or not all(isinstance(u, str) for u in images):
            raise ValueError("Le foto devono arrivare come lista di immagini (data URL).")
        text = (payload.get("text") or "").strip()
        with session() as db:
            c = db.execute("SELECT fullname FROM courses WHERE id=?", (s["course_id"],)).fetchone()
        score, feedback, crit_ok = _grade_photo(it, text, images, c[0] if c else None)
        given = (text + "\n" if text else "") + f"[foto: {min(len(images), MAX_PHOTOS_PER_ANSWER)}]"
        graded_by = "ai"
    elif (payload.get("text") or "").strip():
        given = payload["text"].strip()
        score, feedback, crit_ok = _grade_ai(it, given)
        graded_by = "ai"
    else:
        given, graded_by = None, "io"
        crits = payload.get("self_criteria")
        if crits and rubric:
            crit_ok = [bool(c) for c in crits]
            raw = sum(crit_ok) / len(rubric)
        else:
            raw = float(payload.get("self_score") or 0)
        score = min(SELF_CAP, raw)
    gained = round(10 * KIND_WEIGHT.get(it["kind"], 1) * it["difficulty"] * score)
    # La correzione AI può richiedere tempo. Rileggiamo coda e carta sotto il lock di scrittura.
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        s, q = _load(db, sid)
        entry = _entry(q, idx)
        if (saved := _saved_answer(entry, fingerprint)) is not None:
            return saved
        _require_open(s)
        conf = entry.get("confidence", payload.get("confidence"))
        if conf == 3 and score >= 0.85 or conf == 1 and score < 0.5:
            gained += 3  # sapevi di sapere (o di non sapere): la calibrazione si premia
        if entry.get("boss") and score >= 0.7:
            gained *= 2
        seconds, review_seconds = _answer_times(entry, payload.get("seconds"), submitted_at, graded_by)
        attempt_id, next_due = record_attempt(
            db, _question(db, it["id"]), score, conf, given, feedback, graded_by,
            session_id=sid, seconds=seconds, review_seconds=review_seconds,
        )
        requeued = None
        if score < 0.5 and not entry.get("retry"):
            retry_entry = {"t": "domanda", "item": it["id"], "retry": True}
            requeued = {"idx": len(q["entries"]), **_public_entry(retry_entry, it)}
            q["entries"].append(retry_entry)
        result = {"attempt_id": attempt_id, "score": score, "correct": it["correct"], "answer_md": it["answer_md"], "rubric": rubric,
                  "criteria_ok": crit_ok, "feedback_md": feedback, "graded_by": graded_by, "xp": gained,
                  "retry": requeued is not None, "requeued": requeued, "next_due": next_due, "source": _source(db, it),
                  "seconds": seconds, "review_seconds": review_seconds}
        entry.update(done=True, score=score, seconds=seconds, review_seconds=review_seconds,
                     _answer={"fingerprint": fingerprint, "result": result})
        db.execute("UPDATE study_sessions SET queue=?, xp=xp+? WHERE id=?", (json.dumps(q), gained, sid))
        return result


def answer_photo(sid: int, idx: int, payload: dict) -> dict:
    """Come answer(), ma lo svolgimento arriva come foto (payload["images"]: data URL). Solo domande a risposta scritta."""
    check_data_urls(payload.get("images"))
    with session() as db:
        _, q = _load(db, sid)
        entry = _entry(q, idx)
        if entry["t"] != "domanda":
            raise ValueError("Non è una domanda.")
        kind = _question(db, entry["item"])["kind"]
    if kind in ("multipla", "vero_falso"):
        raise ValueError("Le domande a scelta si risolvono scegliendo l'opzione, non con una foto.")
    return answer(sid, idx, payload)


def finish(sid: int) -> dict:
    from . import plan_progress

    completed = False
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        s, q = _load(db, sid)
        if s["status"] == "abbandonata":
            raise SessionClosed("La sessione è stata abbandonata.")
        ov = overview(s["course_id"])
        ready_after = s["ready_after"] if s["ready_after"] is not None else ov["ready_exam"]
        if s["ended_at"] is None:
            ready_after = ov["ready_exam"]
            db.execute("UPDATE study_sessions SET ended_at=?, status='completata', ready_after=? WHERE id=?",
                       (_now(), ready_after, sid))
            if s["block_id"]:
                completed = plan_progress.record_done(db, s["block_id"])
        wrong = [dict(r) for r in db.execute(
            """SELECT i.id, MIN(a.id) AS attempt_id, i.prompt_md, i.lecture_id, i.t_start, i.doc_id, i.page, t.name AS topic
               FROM study_attempts a JOIN study_items i ON i.id=a.item_id JOIN study_topics t ON t.id=i.topic_id
               WHERE a.session_id=? AND a.score < 0.5 GROUP BY i.id""", (sid,))]
    if completed:
        plan_progress.notify_done(s["block_id"])
    before = q.get("snapshot", {})
    ups = [{"name": t["name"], "from": before.get(str(t["id"]), 0), "to": t["m"], "level_name": t["level_name"]}
           for t in ov["topics"] if t["m"] - before.get(str(t["id"]), 0) >= 0.05]
    done = [e for e in q["entries"] if e["t"] == "domanda" and e.get("done")]
    return {"answered": len(done), "correct": sum(1 for e in done if e["score"] >= 0.7),
            "xp": s["xp"], "ready_before": s["ready_before"], "ready_after": ready_after,
            "topics_up": sorted(ups, key=lambda u: u["from"] - u["to"])[:8], "wrong": wrong,
            "verdict": ov["verdict"], "streak": ov["streak"]}
