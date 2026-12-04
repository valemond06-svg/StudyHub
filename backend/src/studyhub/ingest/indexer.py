"""Indicizzazione incrementale di tutto il materiale dei corsi.

Per ogni cartella corso: moodle/, appelli/, libri_e_appunti/, studio_ai/, appunti_personali/
e le trascrizioni in lezioni/*/transcript.json. Il materiale del corso è deduplicato per
contenuto (sha256); gli appunti personali conservano il proprio documento e la data nel nome.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import zlib
from dataclasses import dataclass
from datetime import datetime
from os import stat_result
from pathlib import Path
from sqlite3 import Row

from rich.console import Console

from ..ai.prompt import is_generated_material
from ..config import settings
from ..db import session
from ..filelock import file_lock
from ..paths import PERSONAL_NOTES_DIR, PERSONAL_NOTES_SQL, is_personal_notes, rel_to_uni, uni_path
from . import vectors
from . import embed
from .chunking import Chunk, chunk_code, chunk_markdown, chunk_pages, chunk_transcript
from .extract import CODE_EXT, SUPPORTED, Extracted, Page, extract

console = Console()
SOURCE_DIRS = ("moodle", "appelli", "libri_e_appunti", "studio_ai")
SKIP_DIRS = {".git", "build", "dist", "obj", "bin", "__pycache__", "hci_data", "analysis_output", "node_modules", "_tmp"}
SKIP_FILES = {"_corso.json", "INDICE.md"}
MAX_BYTES = 300 * 1024 * 1024  # i libri interi scansionati superano i 200 MB


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def register_local_courses() -> None:
    """Cartelle corso senza un corso Moodle (es. 1_Anno/_Superati/Programmazione): righe con id negativo."""
    with session() as db:
        known = {r[0] for r in db.execute("SELECT folder FROM courses WHERE folder IS NOT NULL")}
        for year_dir in sorted(settings.uni_root.glob("[1-5]_Anno")):
            candidates = [d for d in year_dir.iterdir() if d.is_dir() and not d.name.startswith("_")]
            sup = year_dir / "_Superati"
            if sup.is_dir():
                candidates += [d for d in sup.iterdir() if d.is_dir()]
            for d in candidates:
                rel = rel_to_uni(d)
                if rel in known:
                    continue
                cid = -(zlib.crc32(rel.encode()) % 1_000_000_000) - 1
                passed = "_Superati" in d.parts
                db.execute(
                    """INSERT OR IGNORE INTO courses (id, fullname, year_of_study, passed, active, folder)
                       VALUES (?,?,?,?,?,?)""",
                    (cid, d.name.replace("_", " "), int(year_dir.name[0]), int(passed), int(not passed), rel),
                )


def _files(course_dir: Path, source_dirs=SOURCE_DIRS):
    for sub in source_dirs:
        base = course_dir / sub
        if not base.is_dir():
            continue
        for p in base.rglob("*"):
            if (p.is_file() and p.suffix.lower() in SUPPORTED and p.name not in SKIP_FILES
                    and not SKIP_DIRS.intersection(p.relative_to(base).parts[:-1])
                    and not p.name.endswith((".part", ".tmp")) and p.stat().st_size <= MAX_BYTES):
                yield p


def _insert_chunks(db, doc_id: int, course_id: int, kind: str, chunks, *, ocr_source: bool = False) -> int:
    db.executemany(
        """INSERT INTO chunks (doc_id, course_id, kind, page, t_start, t_end, heading, text, ocr_source)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        [(doc_id, course_id, kind, c.page, c.t_start, c.t_end, c.heading, c.text, ocr_source) for c in chunks],
    )
    return len(chunks)


def replace_chunks(db, doc_id: int, course_id: int, kind: str, chunks, *, ocr_source: bool = False) -> int:
    """Sostituisce i chunk di un documento (e i loro vettori) senza toccare il documento. Gli embedding si rifanno."""
    vectors.ensure(db)
    ids = [r[0] for r in db.execute("SELECT id FROM chunks WHERE doc_id=?", (doc_id,))]
    vectors.delete(db, ids)
    db.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
    return _insert_chunks(db, doc_id, course_id, kind, chunks, ocr_source=ocr_source)


def _drop_doc(db, doc_id: int) -> None:
    vectors.ensure(db)
    ids = [r[0] for r in db.execute("SELECT id FROM chunks WHERE doc_id=?", (doc_id,))]
    vectors.delete(db, ids)
    # I duplicati puntavano a questo documento: si tolgono e al prossimo giro vengono reindicizzati.
    db.execute("DELETE FROM documents WHERE duplicate_of=?", (doc_id,))
    db.execute("DELETE FROM documents WHERE id=?", (doc_id,))


def _index_lock():
    # La deduplicazione attraversa i corsi. Serializza chi modifica i documenti senza bloccare le altre scritture SQLite.
    return file_lock(settings.db_path.with_suffix(".index.lock"), "indicizzazione documenti")


def drop_course_index(course: dict) -> None:
    with _index_lock(), session() as db:
        db.execute("BEGIN IMMEDIATE")
        for row in db.execute("SELECT id FROM documents WHERE course_id=? AND duplicate_of IS NULL",
                              (course["id"],)).fetchall():
            _drop_doc(db, row["id"])
        db.execute("DELETE FROM documents WHERE course_id=?", (course["id"],))


def _index_stats() -> dict:
    return {"nuovi": 0, "aggiornati": 0, "duplicati": 0, "chunk": 0, "rimossi": 0, "errori": []}


@dataclass
class _PersonalNote:
    rel: str
    row: Row | None
    stat: stat_result
    sha: str
    pdf: Extracted | None
    chunks: list[Chunk] | None


def _prepare_personal_notes(db, course, root, stats):
    from .ocr import cached_pages

    existing = {row["path"]: row for row in db.execute(
        f"SELECT * FROM documents d WHERE course_id=? AND {PERSONAL_NOTES_SQL}", (course["id"],),
    )}
    changes = []
    for path in _files(root, (PERSONAL_NOTES_DIR,)):
        if path.suffix.lower() != ".pdf":
            continue
        rel = rel_to_uni(path)
        if not is_personal_notes(rel, course["folder"]):
            continue
        row = existing.pop(rel, None)
        stat = path.stat()
        same_stat = row is not None and row["mtime"] == stat.st_mtime and row["size"] == stat.st_size
        sha = row["sha256"] if same_stat else _sha256(path)
        unchanged_pdf = row and row["sha256"] == sha and row["n_pages"] is not None and row["duplicate_of"] is None
        pdf = None
        if not unchanged_pdf:
            try:
                pdf = extract(path)
            except Exception as error:
                stats["errori"].append(f"{rel}: {error}")
                continue
        n_pages = len(pdf.pages) if pdf is not None else row["n_pages"]
        # La cache può arrivare o cambiare anche se il PDF è invariato. Mantiene i vettori dei chunk identici.
        texts = (cached_pages(sha) or [])[:n_pages]
        chunks = chunk_pages([Page(n, text) for n, text in enumerate(texts, 1)], path.stem, min_chars=1)
        old = [tuple(chunk) for chunk in db.execute(
            "SELECT page, heading, text, ocr_source FROM chunks WHERE doc_id=? ORDER BY id", (row["id"],),
        )] if row else []
        if old == [(chunk.page, chunk.heading, chunk.text, 1) for chunk in chunks]:
            chunks = None
        if pdf is not None or chunks is not None or not same_stat:
            changes.append(_PersonalNote(rel, row, stat, sha, pdf, chunks))
    return changes, existing.values()


def _insert_pages(db, doc_id, pages):
    db.executemany(
        "INSERT INTO pages (doc_id, page, chars, is_scan, is_visual) VALUES (?,?,?,?,?)",
        [(doc_id, p.number, len(p.text), int(p.is_scan), int(p.is_visual)) for p in pages],
    )


def _write_personal_notes(db, cid, changes, removed, stats):
    notes_changed = False
    for note in changes:
        row, stat, pdf = note.row, note.stat, note.pdf
        if pdf is None:
            doc_id = row["id"]
            if row["mtime"] != stat.st_mtime or row["size"] != stat.st_size:
                db.execute("UPDATE documents SET mtime=?, size=? WHERE id=?", (stat.st_mtime, stat.st_size, doc_id))
        else:
            fields = (note.sha, stat.st_size, stat.st_mtime, pdf.title, len(pdf.pages),
                      datetime.now().isoformat(timespec="seconds"))
            if row:
                doc_id = row["id"]
                db.execute(
                    """UPDATE documents SET kind='pdf', sha256=?, size=?, mtime=?, title=?, n_pages=?, indexed_at=?,
                              duplicate_of=NULL WHERE id=?""", (*fields, doc_id),
                )
                db.execute("DELETE FROM pages WHERE doc_id=?", (doc_id,))
            else:
                doc_id = db.execute(
                    """INSERT INTO documents (course_id, path, kind, sha256, size, mtime, title, n_pages, indexed_at)
                       VALUES (?, ?, 'pdf', ?, ?, ?, ?, ?, ?)""", (cid, note.rel, *fields),
                ).lastrowid
            _insert_pages(db, doc_id, pdf.pages)
        if note.chunks is not None:
            stats["chunk"] += replace_chunks(db, doc_id, cid, "pdf", note.chunks, ocr_source=True)
        if pdf is not None or note.chunks is not None:
            stats["aggiornati" if row else "nuovi"] += 1
            notes_changed = True
    for row in removed:
        _drop_doc(db, row["id"])
        stats["rimossi"] += 1
        notes_changed = True
    return notes_changed


def index_course(course: dict) -> dict:
    stats, _ = index_course_documents(course)
    return stats


def index_course_documents(course: dict, *, refresh_coverage: bool = False) -> tuple[dict, bool]:
    """Indicizza il corso e salva insieme appunti personali e copertura."""
    from ..study.coverage import recalculate

    root = uni_path(course["folder"])
    stats = _index_stats()
    with _index_lock(), session() as db:
        changes, removed = [], []
        if root.is_dir():
            changes, removed = _prepare_personal_notes(db, course, root, stats)
            _index_normal_documents(db, course, root, stats)
        if changes or removed or refresh_coverage:
            db.execute("BEGIN IMMEDIATE")
            notes_changed = _write_personal_notes(db, course["id"], changes, removed, stats)
            if notes_changed or refresh_coverage:
                coverage_changed = recalculate(db, course["id"])
                return stats, notes_changed or coverage_changed
    return stats, False

def _index_normal_documents(db, course, root, stats):
    seen = set()
    cid = course["id"]
    for path in _files(root):
        rel = rel_to_uni(path)
        if is_personal_notes(rel, course["folder"]):
            continue
        seen.add(rel)
        _index_normal_file(db, cid, path, rel, stats)

    # Trascrizioni delle lezioni
    for lec in db.execute("SELECT * FROM lectures WHERE course_id=?", (course["id"],)).fetchall():
        tpath = uni_path(lec["folder"]) / "transcript.json"
        if not tpath.exists():
            continue
        rel = rel_to_uni(tpath)
        seen.add(rel)
        st = tpath.stat()
        row = db.execute("SELECT * FROM documents WHERE path=?", (rel,)).fetchone()
        if row and row["mtime"] == st.st_mtime:
            continue
        data = json.loads(tpath.read_text(encoding="utf-8"))
        chunks = chunk_transcript(data.get("segments", []), lec["title"])
        with db:
            db.execute("BEGIN IMMEDIATE")
            if row:
                _drop_doc(db, row["id"])
            cur = db.execute(
                """INSERT INTO documents (course_id, path, kind, sha256, size, mtime, title, lecture_id, indexed_at)
                   VALUES (?,?,'transcript',?,?,?,?,?,?)""",
                (cid, rel, f"transcript:{data.get('source', '')}", st.st_size, st.st_mtime, lec["title"], lec["id"],
                 datetime.now().isoformat(timespec="seconds")),
            )
            stats["chunk"] += _insert_chunks(db, cur.lastrowid, cid, "transcript", chunks)
            stats["aggiornati" if row else "nuovi"] += 1

    # File spariti dal disco
    prefix = course["folder"].rstrip("/") + "/"
    removed = [row["id"] for row in db.execute(
        f"""SELECT id, path FROM documents d WHERE course_id=? AND path LIKE ? ESCAPE '\\'
            AND NOT ({PERSONAL_NOTES_SQL})""", (cid, re.sub(r"([%_\\])", r"\\\1", prefix) + "%"),
    ) if row["path"] not in seen]
    if removed:
        with db:
            db.execute("BEGIN IMMEDIATE")
            for doc_id in removed:
                _drop_doc(db, doc_id)
                stats["rimossi"] += 1


def _index_normal_file(db, cid, path, rel, stats):
    st = path.stat()
    row = db.execute("SELECT * FROM documents WHERE path=?", (rel,)).fetchone()
    if row and row["mtime"] == st.st_mtime and row["size"] == st.st_size:
        return
    sha = _sha256(path)
    if row and row["sha256"] == sha:
        with db:
            db.execute("UPDATE documents SET mtime=?, size=? WHERE id=?", (st.st_mtime, st.st_size, row["id"]))
        return

    original = db.execute(
        f"""SELECT id FROM documents d WHERE sha256=? AND duplicate_of IS NULL AND path<>?
            AND NOT ({PERSONAL_NOTES_SQL})""", (sha, rel),
    ).fetchone()
    if original is None:
        try:
            ex = extract(path)
        except Exception as e:
            stats["errori"].append(f"{rel}: {e}")
            stats["aggiornati" if row else "nuovi"] += 1
            if row:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    _drop_doc(db, row["id"])
            return
        if ex.kind in ("pdf", "pptx"):
            chunks = chunk_pages(ex.pages, path.stem)
        elif ex.kind == "code" or path.suffix.lower() in CODE_EXT:
            chunks = chunk_code(ex.pages[0].text, path.name)
        else:
            chunks = chunk_markdown(ex.pages[0].text, path.stem)

    now = datetime.now().isoformat(timespec="seconds")
    with db:
        db.execute("BEGIN IMMEDIATE")
        if row:
            _drop_doc(db, row["id"])
        stats["aggiornati" if row else "nuovi"] += 1
        if original:
            db.execute("""INSERT INTO documents (course_id, path, kind, sha256, size, mtime, title, duplicate_of, indexed_at)
                          VALUES (?,?,?,?,?,?,?,?,?)""",
                       (cid, rel, path.suffix.lower().lstrip("."), sha, st.st_size, st.st_mtime, path.stem, original[0], now))
            stats["duplicati"] += 1
            return
        doc_id = db.execute(
            """INSERT INTO documents (course_id, path, kind, sha256, size, mtime, title, n_pages, indexed_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (cid, rel, ex.kind, sha, st.st_size, st.st_mtime, ex.title, len(ex.pages), now),
        ).lastrowid
        if ex.kind in ("pdf", "pptx"):
            _insert_pages(db, doc_id, ex.pages)
        # I file generati possono incorporare fonti OCR (anche negli export senza metadati).
        stats["chunk"] += _insert_chunks(db, doc_id, cid, ex.kind, chunks, ocr_source=is_generated_material(rel))


def embed_pending(on_progress=None, stop_event: threading.Event | None = None) -> int:
    """Calcola e salva gli embedding mancanti, un blocco (LOCK_BLOCK chunk) alla volta.

    Ogni blocco è salvato nel DB appena calcolato: se il lock GPU scade a metà, EmbeddingError
    propaga come prima ma il lavoro già fatto resta salvato (il giro successivo riparte dal resto).
    Se `stop_event` è impostato tra un blocco e l'altro, si ferma pulito e ritorna quanti ne ha salvati."""
    with session() as db:
        vectors.ensure(db)
        rows = db.execute(
            f"""SELECT c.id, c.course_id, c.heading, c.text FROM chunks c JOIN documents d ON d.id=c.doc_id
                WHERE c.embedding IS NULL AND NOT ({PERSONAL_NOTES_SQL}) ORDER BY c.id""",
        ).fetchall()
    if not rows:
        return 0
    done = 0
    texts = [f"{r['heading']}\n{r['text']}" for r in rows]
    for i, vecs in embed.iter_embed_blocks(texts, stop_event):
        part = rows[i:i + len(vecs)]
        with session() as db:
            vectors.store(db, [r["id"] for r in part], [r["course_id"] for r in part], vecs)
        done += len(part)
        if on_progress:
            on_progress(done, len(rows))
    return done
