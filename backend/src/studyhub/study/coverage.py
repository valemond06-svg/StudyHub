"""Copertura dei topic sulla trascrizione indicizzata degli appunti personali."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import PurePosixPath
from sqlite3 import Connection, Row

from ..db import session
from ..ingest.indexer import index_course_documents
from ..paths import PERSONAL_NOTES_SQL
from ..search import STOPWORDS

MIN_SCORE = 0.72
TITLE_WEIGHT = 0.65
GENERIC_TERMS = STOPWORDS | set("""abbiamo alcuni altre altri avere bene contenuto corso esempio esercizi fatto
forma generale invece lezione metodo nostri nostra parte perche piu punto riguarda sapere scheda senza serve
stato stessa stesso tema teoria tutto usato usare viene vengono volta""".split())
NOTES_DATE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})_")


def _terms(text: str) -> set[str]:
    text = re.sub(r"\\[a-zA-Z]+", " ", text)
    text = "".join(char for char in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(char))
    return set(re.findall(r"[^\W\d_]{3,}", text)) - GENERIC_TERMS


def _notes_day(path: str) -> date | None:
    match = NOTES_DATE.match(PurePosixPath(path).name)
    if match:
        try:
            return date.fromisoformat(match[1])
        except ValueError:
            pass
    return None


def documents(db: Connection, course_id: int) -> list[Row]:
    return db.execute(
        f"""SELECT id, path, sha256, n_pages FROM documents d
            WHERE course_id=? AND kind='pdf' AND {PERSONAL_NOTES_SQL} ORDER BY id""",
        (course_id,),
    ).fetchall()


def pages_by_content(docs: list[Row], since: date | None = None) -> dict[str, int]:
    """Conta una volta sola le copie dello stesso PDF, anche se hanno date diverse."""
    pages = {}
    for doc in docs:
        day = _notes_day(doc["path"])
        if doc["n_pages"] is not None and (since is None or (day is not None and day >= since)):
            pages[doc["sha256"]] = max(pages.get(doc["sha256"], 0), doc["n_pages"])
    return pages


def recalculate(db: Connection, course_id: int) -> bool:
    """Aggiorna solo i documenti la cui copertura è cambiata. Il chiamante gestisce la transazione."""
    docs = documents(db, course_id)
    if not docs:
        return False
    dates = {doc["id"]: _notes_day(doc["path"]) for doc in docs}
    matches = defaultdict(dict)
    topics = db.execute(
        "SELECT id, name, summary_md FROM study_topics WHERE course_id=? AND hidden=0 ORDER BY id", (course_id,),
    )
    for topic in topics:
        title = _terms(topic["name"])
        summary = _terms(topic["summary_md"] or "") - title
        if not title or not summary or len(title | summary) < 3:
            continue
        min_summary = min(len(summary), max(1, 3 - len(title)))
        # I topic non hanno vettori salvati. FTS5 restringe ai chunk che contengono tutti i termini del titolo.
        query = "text : (" + " AND ".join(f'"{term}"' for term in sorted(title)) + ")"
        candidates = db.execute(
            f"""SELECT c.doc_id, c.page, c.text FROM chunks_fts JOIN chunks c ON c.id=chunks_fts.rowid
                JOIN documents d ON d.id=c.doc_id
                WHERE chunks_fts MATCH ? AND d.course_id=? AND d.kind='pdf' AND {PERSONAL_NOTES_SQL}
                ORDER BY bm25(chunks_fts, 0.0, 1.0), c.page, c.id""",
            (query, course_id),
        )
        for chunk in candidates:
            terms = _terms(chunk["text"])
            overlap = len(terms & summary)
            if not title <= terms or overlap < min_summary:
                continue
            score = TITLE_WEIGHT + (1 - TITLE_WEIGHT) * (overlap / len(summary))
            if score < MIN_SCORE:
                continue
            best = matches[chunk["doc_id"]].get(topic["id"])
            if best is None or score > best[0]:
                day = dates[chunk["doc_id"]]
                matches[chunk["doc_id"]][topic["id"]] = (score, chunk["page"], day.isoformat() if day else None)

    changed = False
    for doc in docs:
        doc_id = doc["id"]
        previous = {row["topic_id"]: (row["score"], row["page"], row["covered_on"]) for row in db.execute(
            "SELECT topic_id, score, page, covered_on FROM topic_coverage WHERE doc_id=?", (doc_id,),
        )}
        current = {topic_id: (round(score, 4), page, day) for topic_id, (score, page, day) in matches[doc_id].items()}
        if current == previous:
            continue
        changed = True
        db.execute("DELETE FROM topic_coverage WHERE doc_id=?", (doc_id,))
        db.executemany("INSERT INTO topic_coverage (topic_id, doc_id, score, page, covered_on) VALUES (?, ?, ?, ?, ?)",
                       [(topic_id, doc_id, *match) for topic_id, match in current.items()])
    return changed


def entries(db: Connection, course_id: int) -> list[dict]:
    return [dict(row) for row in db.execute(
        f"""SELECT t.id AS topic_id, t.name AS topic, d.id AS doc_id, d.title AS document, d.path,
                   tc.page, tc.score, tc.covered_on
            FROM topic_coverage tc JOIN study_topics t ON t.id=tc.topic_id JOIN documents d ON d.id=tc.doc_id
            WHERE t.course_id=? AND d.course_id=t.course_id AND t.hidden=0 AND d.kind='pdf'
              AND {PERSONAL_NOTES_SQL}
            ORDER BY t.name COLLATE NOCASE, d.path""", (course_id,),
    )]


def for_course(course_id: int) -> list[dict]:
    with session() as db:
        if not db.execute("SELECT 1 FROM courses WHERE id=?", (course_id,)).fetchone():
            raise LookupError("Corso non trovato")
        return entries(db, course_id)


def refresh_course(course: dict) -> tuple[dict, list[str], bool]:
    index_stats, changed = index_course_documents(course, refresh_coverage=True)
    with session() as db:
        db.execute("BEGIN")
        matches = entries(db, course["id"])
        pages = pages_by_content(documents(db, course["id"]))
        report = {"documenti": len(pages), "pagine": sum(pages.values()),
                  "argomenti": list(dict.fromkeys(match["topic"] for match in matches))}
    return report, index_stats["errori"], changed
