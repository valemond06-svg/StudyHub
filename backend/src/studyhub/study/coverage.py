"""Copertura dei topic sulla trascrizione indicizzata degli appunti personali."""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import PurePosixPath
from sqlite3 import Connection, Row

from .. import brain_events
from ..db import session
from ..ingest.indexer import index_course_documents
from ..paths import PERSONAL_NOTES_SQL
from ..search import STOPWORDS

MIN_TITLE_SHARE = 0.6
MIN_SUMMARY_TERMS = 3
TITLE_WEIGHT = 0.65
GENERIC_TERMS = STOPWORDS | set("""abbiamo alcuni altre altri avere bene contenuto corso esempio esercizi fatto
forma generale invece lezione metodo nostri nostra parte perche piu punto riguarda sapere scheda senza serve
agl all coll dagl dagli dall dallo degl dell gl ha hai hanno nell nello negli sui sugli sull sullo sulle
quel quest qual stessa stesso tema teoria tutto usato usare viene vengono volta
an are as at be been being both by can could do does each for from has have here how if into it its may more
must no of on only or other our should so some than that their them then there these they this those through
under up us used using was we were what when where which while will with would you your""".split())
LATEX = re.compile(
    r"\$\$.*?\$\$|\$[^$\n]*\$|\\\(.*?\\\)|\\\[.*?\\\]"
    r"|\\begin\{(?P<env>(?:equation|align|alignat|gather|multline)\*?)\}.*?\\end\{(?P=env)\}"
    r"|\\[a-zA-Z]+",
    re.DOTALL,
)
WORD = re.compile(r"[^\W\d_]{2,}")
SYNONYMS = {
    "stallo": "deadlock",
    "stalli": "deadlock",
    "safe": "sicuro",
    "unsafe": "insicuro",
    "banker": "banchiere",
    "sde": "sovrapposizione",
}
NOTES_DATE = re.compile(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})_")
# Termini che distinguono varianti con quasi tutto il resto del titolo in comune.
REQUIRED_TITLE_TERMS = {"static", "dinami"}


def _root(word: str) -> str:
    word = SYNONYMS.get(word, word)
    if 4 <= len(word) <= 6 and word[-1] in "aeio":
        return word[:-1]
    return word[:6]


def _terms(text: str) -> set[str]:
    text = LATEX.sub(" ", text)
    text = "".join(char for char in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(char))
    return {_root(word) for word in WORD.findall(text) if word not in GENERIC_TERMS}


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
    pages = defaultdict(dict)
    for chunk in db.execute(
        f"""SELECT c.doc_id, c.page, c.text FROM chunks c JOIN documents d ON d.id=c.doc_id
            WHERE d.course_id=? AND d.kind='pdf' AND {PERSONAL_NOTES_SQL}
            ORDER BY c.doc_id, c.page, c.id""", (course_id,),
    ):
        pages[chunk["doc_id"]].setdefault(chunk["page"], set()).update(_terms(chunk["text"]))

    topics = []
    for topic in db.execute(
        "SELECT id, name, summary_md FROM study_topics WHERE course_id=? AND hidden=0 ORDER BY id", (course_id,),
    ):
        title = _terms(topic["name"])
        summary = _terms(topic["summary_md"] or "") - title
        if len(title) >= 2 and summary:
            topics.append((topic["id"], title, summary))

    changed = False
    for doc in docs:
        doc_id = doc["id"]
        doc_pages = pages[doc_id]
        terms = set().union(*doc_pages.values())
        day = _notes_day(doc["path"])
        covered_on = day.isoformat() if day else None
        current = {}
        for topic_id, title, summary in topics:
            if not (title & REQUIRED_TITLE_TERMS) <= terms:
                continue
            title_hits = len(terms & title)
            title_share = title_hits / len(title)
            summary_hits = len(terms & summary)
            if title_hits < 2 or title_share < MIN_TITLE_SHARE or summary_hits < min(len(summary), MIN_SUMMARY_TERMS):
                continue
            score = TITLE_WEIGHT * title_share + (1 - TITLE_WEIGHT) * summary_hits / len(summary)
            # L'idoneità è a livello di documento. La pagina è il riferimento più pertinente.
            best = max(
                doc_pages,
                key=lambda page: (
                    TITLE_WEIGHT * len(doc_pages[page] & title) / len(title)
                    + (1 - TITLE_WEIGHT) * len(doc_pages[page] & summary) / len(summary),
                    page is not None,
                ),
            )
            current[topic_id] = (round(score, 4), best, covered_on)

        previous = {row["topic_id"]: (row["score"], row["page"], row["covered_on"]) for row in db.execute(
            "SELECT topic_id, score, page, covered_on FROM topic_coverage WHERE doc_id=? AND source='auto'", (doc_id,),
        )}
        if current == previous:
            continue
        changed = True
        db.execute("DELETE FROM topic_coverage WHERE doc_id=? AND source='auto'", (doc_id,))
        db.executemany("INSERT INTO topic_coverage (topic_id, doc_id, score, page, covered_on) VALUES (?, ?, ?, ?, ?)",
                       [(topic_id, doc_id, *match) for topic_id, match in current.items()])
    return changed


def entries(db: Connection, course_id: int) -> list[dict]:
    return [dict(row) for row in db.execute(
        f"""SELECT t.id AS topic_id, t.name AS topic, d.id AS doc_id, d.title AS document, d.path,
                   tc.page, tc.score, tc.covered_on, tc.source
            FROM topic_coverage tc JOIN study_topics t ON t.id=tc.topic_id JOIN documents d ON d.id=tc.doc_id
            WHERE t.course_id=? AND d.course_id=t.course_id AND t.hidden=0 AND d.kind='pdf'
              AND tc.source='auto' AND {PERSONAL_NOTES_SQL}
            UNION ALL
            SELECT t.id, t.name, NULL, NULL, NULL, NULL, NULL, m.covered_on, 'manual'
            FROM topic_coverage_manual m JOIN study_topics t ON t.id=m.topic_id
            WHERE t.course_id=? AND t.hidden=0
            UNION ALL
            SELECT t.id, t.name, NULL, NULL, NULL, NULL, c.score, c.covered_on, 'test'
            FROM topic_coverage_test c JOIN study_topics t ON t.id=c.topic_id
            WHERE t.course_id=? AND t.hidden=0
            ORDER BY topic COLLATE NOCASE, path""", (course_id, course_id, course_id),
    )]


def _require_course(db: Connection, course_id: int) -> None:
    if not db.execute("SELECT 1 FROM courses WHERE id=?", (course_id,)).fetchone():
        raise LookupError("Corso non trovato")


def for_course(course_id: int) -> list[dict]:
    with session() as db:
        _require_course(db, course_id)
        return entries(db, course_id)


def topics_for_course(course_id: int) -> list[dict]:
    with session() as db:
        db.execute("BEGIN")
        _require_course(db, course_id)
        sources = defaultdict(set)
        for entry in entries(db, course_id):
            sources[entry["topic_id"]].add(entry["source"])
        return [
            {"id": row["id"], "name": row["name"], "auto": "auto" in sources[row["id"]],
             "manual": "manual" in sources[row["id"]], "test": "test" in sources[row["id"]]}
            for row in db.execute(
                """SELECT id, name FROM study_topics WHERE course_id=? AND hidden=0
                   ORDER BY name COLLATE NOCASE, id""", (course_id,),
            )
        ]


def set_manual(topic_id: int, covered: bool) -> None:
    with session() as db:
        db.execute("BEGIN IMMEDIATE")
        topic = db.execute("SELECT course_id FROM study_topics WHERE id=? AND hidden=0", (topic_id,)).fetchone()
        if topic is None:
            raise LookupError("Argomento non trovato")
        if covered:
            db.execute(
                """INSERT INTO topic_coverage_manual (topic_id, covered_on) VALUES (?, ?)
                   ON CONFLICT(topic_id) DO UPDATE SET note=NULL
                   WHERE topic_coverage_manual.note LIKE 'plan:guidata:%'""", (topic_id, date.today().isoformat()),
            )
        else:
            db.execute("DELETE FROM topic_coverage_manual WHERE topic_id=?", (topic_id,))
    brain_events.send("studyhub.carico_aggiornato", {"course_id": topic["course_id"]})


def refresh_course(course: dict) -> tuple[dict, list[str], bool]:
    index_stats, changed = index_course_documents(course, refresh_coverage=True)
    with session() as db:
        db.execute("BEGIN")
        matches = entries(db, course["id"])
        pages = pages_by_content(documents(db, course["id"]))
        report = {"documenti": len(pages), "pagine": sum(pages.values()),
                  "argomenti": list(dict.fromkeys(match["topic"] for match in matches if match["source"] == "auto"))}
    return report, index_stats["errori"], changed
