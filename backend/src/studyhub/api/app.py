"""Server StudyHub: API JSON, file delle lezioni e player."""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from functools import lru_cache
from math import ceil
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..ai.vision import MAX_DECODED_BYTES, render_pdf_data_url
from ..config import get_or_create_api_token, ui_dist_path
from ..db import session
from ..paths import uni_path
from . import phone_bridge
from .auth import get_current_token
from .csrf import CSRFMiddleware, csrf_protect
from .log_redaction import install_log_redaction
from .study_routes import BlockId, router as study_router

_SETUP_RATE_LIMIT_SECONDS = 60
_setup_rate_limit: dict[tuple[str, str], float] = {}
_setup_lock = Lock()


async def setup_rate_limit(
    request: Request,
    _token: str = Depends(get_current_token),
    _csrf: None = Depends(csrf_protect),
) -> None:
    """Una richiesta per finestra, per indirizzo client ed endpoint di setup."""
    remote_ip = request.client.host if request.client else "unknown"
    key = (remote_ip, request.url.path)
    with _setup_lock:
        now = monotonic()
        for expired in [k for k, deadline in _setup_rate_limit.items() if deadline <= now]:
            del _setup_rate_limit[expired]
        if key in _setup_rate_limit:
            raise HTTPException(
                429, "Troppe richieste di configurazione. Riprova fra poco.",
                headers={"Retry-After": str(ceil(_setup_rate_limit[key] - now))},
            )
        _setup_rate_limit[key] = now + _SETUP_RATE_LIMIT_SECONDS


STATIC = Path(__file__).parent / "static"
SESSION_CLEANUP_INTERVAL = 60  # secondi


async def _cleanup_study_sessions() -> None:
    from ..study.focus import expire
    from ..study.session import abandon_expired

    for operation in (abandon_expired, expire):
        try:
            await asyncio.to_thread(operation)
        except Exception:
            logging.getLogger(__name__).exception("Chiusura delle sessioni scadute non riuscita")


async def _expire_study_sessions() -> None:
    while True:
        await asyncio.sleep(SESSION_CLEANUP_INTERVAL)
        await _cleanup_study_sessions()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Avvia la coda AI e la pulizia delle sessioni scadute."""
    install_log_redaction()
    logging.getLogger("uvicorn.access").addFilter(phone_bridge.public_links_log_filter)
    from ..ai import jobs

    try:
        jobs.start_if_needed()
    except Exception:  # il server deve partire comunque
        logging.getLogger(__name__).exception("coda AI: avvio non riuscito")
    await _cleanup_study_sessions()
    cleanup = asyncio.create_task(_expire_study_sessions())
    try:
        yield
    finally:
        cleanup.cancel()
        with suppress(asyncio.CancelledError):
            await cleanup


app = FastAPI(title="StudyHub", lifespan=_lifespan)


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost", "testclient", "::ffff:127.0.0.1")


def _can_bootstrap_ui_cookie(request: Request) -> bool:
    if not request.client or not _is_loopback(request.client.host):
        return False
    try:
        host = request.url.hostname or ""
    except ValueError:
        return False
    # Un dominio esterno può risolvere verso il loopback (DNS rebinding).
    return _is_loopback(host) or host == "testserver"


_PHONE_LINK_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_LAN_PUBLIC_PREFIXES = ("/collega/", "/scatta/", "/api/phone-bridge/public/")


class _NetworkGuardMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        kind = phone_bridge.network_kind(client[0]) if client else None
        path = scope["path"]
        if kind is None:
            await JSONResponse({"detail": "Rete non autorizzata."}, 403)(scope, receive, send)
            return
        if kind == "lan" and not phone_bridge.lan_allowed():
            await JSONResponse({"detail": "Collegamento solo via Tailscale: attiva Tailscale sul telefono"}, 403)(
                scope, receive, send,
            )
            return
        if kind != "loopback" and path.startswith("/api/setup"):
            await JSONResponse({"detail": "Configurazione consentita solo dal PC."}, 403)(scope, receive, send)
            return
        needs_auth = False
        if scope["method"] != "OPTIONS" and not path.startswith(_LAN_PUBLIC_PREFIXES):
            if kind == "lan" and path != "/api/health":
                needs_auth = True
            elif kind == "tailscale" and path.startswith("/api/") and path not in ("/api/health", "/api/csrf"):
                needs_auth = True
        if needs_auth:
            request = Request(scope)
            try:
                await get_current_token(request.headers.get("authorization"), request.cookies.get("api_token"))
            except (HTTPException, TypeError):
                await JSONResponse({"detail": "Autenticazione richiesta."}, 401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class _LocalCORSMiddleware(CORSMiddleware):
    def __init__(self, app: ASGIApp, **kwargs):
        super().__init__(app, **kwargs)
        self.same_host_cors = CORSMiddleware(app, allow_origin_regex=r".+", **kwargs)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope) if scope["type"] == "http" else Headers()
        origin = headers.get("origin")
        if origin is None or self.is_allowed_origin(origin):
            await super().__call__(scope, receive, send)
            return

        try:
            parsed = urlsplit(origin)
        except ValueError:
            parsed = None
        if (parsed and parsed.scheme in ("http", "https") and parsed.hostname
                and phone_bridge.network_kind(parsed.hostname) and parsed.hostname not in ("localhost", "testclient")
                and not (parsed.path or parsed.query or parsed.fragment)
                and parsed.username is None and parsed.netloc.lower() == headers.get("host", "").lower()):
            await self.same_host_cors(scope, receive, send)
            return

        async def send_without_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [
                    (name, value) for name, value in message.get("headers", [])
                    if not name.lower().startswith(b"access-control-")
                ]
            await send(message)

        await super().__call__(scope, receive, send_without_cors)


app.add_middleware(
    _LocalCORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8765",
        "http://localhost:8765",
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token", "X-Requested-With"],
    expose_headers=["X-CSRF-Token", "Retry-After"],
)

# CSRF Middleware - sets csrf_token cookie on all responses
app.add_middleware(CSRFMiddleware)
app.add_middleware(_NetworkGuardMiddleware)

def _json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _lecture(lecture_id: int) -> dict:
    with session() as db:
        row = db.execute("SELECT * FROM lectures WHERE id=?", (lecture_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Lezione non trovata")
    return dict(row)


@app.get("/api/courses")
def courses(token: str = Depends(get_current_token)):
    with session() as db:
        rows = db.execute(
            """SELECT c.id, c.fullname, c.year_of_study, c.passed, c.active, c.priority, c.folder, c.stage,
                      COUNT(l.id) AS lectures, SUM(l.status IN ('media_ok','trascritta')) AS ready
               FROM courses c LEFT JOIN lectures l ON l.course_id = c.id
               GROUP BY c.id ORDER BY c.active DESC, c.year_of_study DESC, c.priority DESC, c.fullname"""
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/courses/{course_id}")
def course_detail(course_id: int, token: str = Depends(get_current_token)):
    with session() as db:
        row = db.execute(
            """SELECT c.id, c.fullname, c.year_of_study, c.passed, c.active, c.priority, c.folder, c.stage,
                      COUNT(l.id) AS lectures, SUM(l.status IN ('media_ok','trascritta')) AS ready
               FROM courses c LEFT JOIN lectures l ON l.course_id = c.id
               WHERE c.id = ? GROUP BY c.id""", (course_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "Course not found")
        return dict(row)


@app.get("/api/courses/{course_id}/lectures")
def lectures(course_id: int, token: str = Depends(get_current_token)):
    with session() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM lectures WHERE course_id=? ORDER BY date, number", (course_id,)).fetchall()]
    for r in rows:
        if r.get("panopto_id") or (r.get("viewer_url") and "panopto" in r.get("viewer_url", "")):
            r["video_type"] = "panopto"
        elif r.get("media_url"):
            r["video_type"] = "moodle"
        else:
            r["video_type"] = "standard"
    return rows


@app.get("/api/courses/{course_id}/notes-index")
def notes_index(course_id: int, token: str = Depends(get_current_token)):
    """Id delle lezioni del corso che hanno già gli appunti AI (per lo stato nell'elenco)."""
    with session() as db:
        return [r[0] for r in db.execute(
            "SELECT DISTINCT target_id FROM ai_outputs WHERE kind='lecture_notes' AND course_id=?", (course_id,))]


def _course_row(course_id: int) -> dict:
    with session() as db:
        row = db.execute("SELECT id, fullname, folder FROM courses WHERE id=?", (course_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Corso non trovato")
    return dict(row)


@app.get("/api/courses/{course_id}/documents")
def course_documents(
    course_id: int, category: str | None = None, limit: int = Query(500, ge=0, le=500),
    offset: int = Query(0, ge=0), token: str = Depends(get_current_token),
):
    """Materiale del corso per categoria (esami passati, soluzioni, formulari...), dalla classificazione di docclass."""
    _course_row(course_id)
    with session() as db:
        categories = [dict(r) for r in db.execute(
            """SELECT t.category, COUNT(*) AS count FROM doc_tags t JOIN documents d ON d.id=t.doc_id
               WHERE d.course_id=? AND d.duplicate_of IS NULL GROUP BY t.category ORDER BY 2 DESC, 1""", (course_id,))]
        where, args = "d.course_id=? AND d.duplicate_of IS NULL", [course_id]
        if category:
            where += " AND t.category=?"
            args.append(category)
        documents = [dict(r) for r in db.execute(
            f"""SELECT d.id, d.title, d.path, d.kind, d.n_pages, t.category, t.exam_date
                FROM doc_tags t JOIN documents d ON d.id=t.doc_id WHERE {where}
                ORDER BY t.category, t.exam_date DESC, d.path, d.id LIMIT ? OFFSET ?""",
            [*args, limit + 1, offset])] if limit else []
    next_offset = offset + limit if len(documents) > limit else None
    documents = documents[:limit]
    for d in documents:
        d["name"] = Path(d.pop("path")).name
    return {"categories": categories, "documents": documents, "next_offset": next_offset}


@app.get("/api/courses/{course_id}/announcements")
def course_announcements(course_id: int, last: int = 10, token: str = Depends(get_current_token)):
    """Ultimi avvisi Moodle del docente (dal file moodle/_avvisi.md scritto dal sync), dal più recente."""
    course = _course_row(course_id)
    if not course["folder"]:
        return {"items": []}
    path = uni_path(course["folder"]) / "moodle" / "_avvisi.md"
    if not path.is_file():
        return {"items": []}
    parts = [p.strip() for p in path.read_text(encoding="utf-8").split("\n\n---\n\n") if p.strip()]
    return {"items": parts[:max(1, min(last, 30))]}


@app.get("/api/lectures/{lecture_id}")
def lecture(lecture_id: int, token: str = Depends(get_current_token)):
    lec = _lecture(lecture_id)
    d = uni_path(lec["folder"])
    meta = _json(d / "lezione.json", {})
    from ..media import storage
    videos = [k for k, p in (meta.get("video") or {}).items() if (q := storage.resolve_media(p)) and q.exists()]
    slides = _json(d / "slides.json", [])
    has_local_audio = (d / "audio.opus").is_file()
    has_local_slides = bool(slides) and (d / "slides").is_dir()

    # Normalizzazione Panopto
    panopto_id = lec.get("panopto_id")
    viewer_url = lec.get("viewer_url")
    if not panopto_id and viewer_url and "id=" in viewer_url:
        import urllib.parse
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(viewer_url).query)
        panopto_id = qs.get("id", [None])[0]

    panopto_embed_url = None
    if panopto_id:
        panopto_embed_url = f"https://univr.cloud.panopto.eu/Panopto/Pages/Embed.aspx?id={panopto_id}&autoplay=false&offerviewer=true&showtitle=true&showbrand=true&start=0&interactivity=all"
        if not viewer_url:
            viewer_url = f"https://univr.cloud.panopto.eu/Panopto/Pages/Viewer.aspx?id={panopto_id}&instance=MoodleDidattica"

    media_url = lec.get("media_url")

    video_modes = []
    if panopto_embed_url or panopto_id:
        video_modes.append("panopto")
    if media_url:
        video_modes.append("moodle")
    if videos:
        video_modes.append("drive")
    if has_local_slides:
        video_modes.append("slides")

    default_mode = "empty"
    if "panopto" in video_modes:
        default_mode = "panopto"
    elif "moodle" in video_modes:
        default_mode = "moodle"
    elif "drive" in video_modes:
        default_mode = "drive"
    elif "slides" in video_modes:
        default_mode = "slides"

    return {
        **lec,
        "panopto_id": panopto_id,
        "viewer_url": viewer_url,
        "panopto_embed_url": panopto_embed_url,
        "media_url": media_url,
        "has_local_audio": has_local_audio,
        "has_local_slides": has_local_slides,
        "video_modes": video_modes,
        "default_mode": default_mode,
        "videos": videos,  # video archiviati su Google Drive, guardabili in streaming
        "slides": slides,
        "transcript": _json(d / "transcript.json", {"segments": []}),
        "silences": _json(d / "silences.json", []),
    }


@app.get("/video/{lecture_id}/{kind}")
def lecture_video(lecture_id: int, kind: str, token: str = Depends(get_current_token)):
    """Video archiviato su Drive: solo percorsi registrati in lezione.json e dentro media_root."""
    from ..media import storage
    meta = _json(uni_path(_lecture(lecture_id)["folder"]) / "lezione.json", {})
    path = storage.resolve_media((meta.get("video") or {}).get(kind))
    root = storage.media_root()
    if not path or root is None or not path.resolve().is_relative_to(root.resolve()) or not path.exists():
        raise HTTPException(404, "Video non disponibile (Google Drive avviato?)")
    return FileResponse(path, media_type="video/mp4")


@app.get("/api/health")
def health():
    """Sonda pubblica per il launcher (apri_studyhub.vbs): nessun dato, nessun token."""
    return {"ok": True}


@app.get("/api/storage")
def storage_status(token: str = Depends(get_current_token)):
    import shutil

    from ..media import storage
    root = storage.media_root()
    free = shutil.disk_usage(uni_path(".")).free
    return {"media_root": str(root) if root else None, "free_gb": round(free / 1e9, 1)}


@app.get("/media/{lecture_id}/{rel:path}")
def media(lecture_id: int, rel: str, token: str = Depends(get_current_token)):
    base = uni_path(_lecture(lecture_id)["folder"]).resolve()
    target = (base / rel).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise HTTPException(404)
    return FileResponse(target)


def _search(q: str, course_id: int | None, year: int | None, limit: int, *, semantic: bool) -> dict:
    from ..search import search
    ids = [course_id] if course_id is not None else None
    if ids is None and year is not None:
        with session() as db:
            ids = [r[0] for r in db.execute("SELECT id FROM courses WHERE year_of_study=?", (year,))]
    return search(q, ids, max(0, min(limit, 50)), semantic=semantic, include_notes=True)


@app.get("/api/search")
def api_search(q: str, course_id: int | None = None, year: int | None = None, limit: int = 20, token: str = Depends(get_current_token)):
    return _search(q, course_id, year, limit, semantic=False)


class SearchRequest(BaseModel):
    q: str
    course_id: int | None = None
    year: int | None = None
    limit: int = 20


@app.post("/api/search")
def semantic_search(body: SearchRequest, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    return _search(body.q, body.course_id, body.year, body.limit, semantic=True)


def _document(doc_id: int) -> dict:
    with session() as db:
        row = db.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Documento non trovato")
    return dict(row)


@app.get("/api/docs/{doc_id}")
def doc_info(doc_id: int, token: str = Depends(get_current_token)):
    d = _document(doc_id)
    with session() as db:
        d["pages"] = [dict(r) for r in db.execute("SELECT page, chars, is_scan, is_visual FROM pages WHERE doc_id=?", (doc_id,))]
    return d


@app.get("/api/docs/{doc_id}/file")
def doc_file(doc_id: int, token: str = Depends(get_current_token)):
    path = uni_path(_document(doc_id)["path"])
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, content_disposition_type="inline", filename=path.name)


@app.get("/api/docs/{doc_id}/page/{page}.png")
def doc_page(doc_id: int, page: int, dpi: int = 110, token: str = Depends(get_current_token)):
    from ..ingest.extract import render_page
    d = _document(doc_id)
    if d["kind"] != "pdf" or not 1 <= page <= (d["n_pages"] or 0):
        raise HTTPException(404)
    return FileResponse(render_page(uni_path(d["path"]), page, d["sha256"], dpi=max(60, min(dpi, 200))))


@app.get("/api/lectures/{lecture_id}/notes")
def lecture_notes(lecture_id: int, token: str = Depends(get_current_token)):
    from ..ai.lecture_notes import existing
    out = existing(lecture_id)
    if not out or not uni_path(out["md_path"]).exists():
        return {"exists": False}
    data = _json(uni_path(out["json_path"]), {})
    return {"exists": True, "md": uni_path(out["md_path"]).read_text(encoding="utf-8"), "model": out["model"],
            "created_at": out["created_at"], "input_tokens": out["input_tokens"], "output_tokens": out["output_tokens"],
            "flashcard": data.get("flashcard", []), "sources": data.get("sources", [])}


@app.post("/api/lectures/{lecture_id}/notes")
def request_notes(lecture_id: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    """Avviato SOLO da un click: mette in coda la lezione per l'elaborazione AI."""
    from ..ai import jobs
    _lecture(lecture_id)
    return {"queued": jobs.enqueue([lecture_id])}


@app.post("/api/ai/queue")
def queue_course(course_id: int, limit: int = 3, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    """Coda manuale: le prime N lezioni del corso non ancora elaborate."""
    from ..ai import jobs
    from ..ai.lecture_notes import existing
    with session() as db:
        rows = db.execute("SELECT id FROM lectures WHERE course_id=? AND status IN ('media_ok','trascritta') "
                          "ORDER BY date, number", (course_id,)).fetchall()
    todo = [r[0] for r in rows if not existing(r[0])][:max(1, min(limit, 10))]
    return {"queued": jobs.enqueue(todo)}


@app.get("/api/ai/status")
def ai_status(token: str = Depends(get_current_token)):
    """RESTituisce lo stato della coda AI e i job attivi."""
    from ..ai import jobs
    return jobs.status()


@app.get("/api/ai/providers")
def ai_providers(token: str = Depends(get_current_token)) -> dict:
    from ..ai.health import providers
    return providers()


@app.get("/api/ai/pannello")
def ai_pannello(token: str = Depends(get_current_token)):
    """Coda AI, arretrati, finestra Pro, turno di notte e diagnostica dei provider."""
    from ..ai import pannello
    return pannello.dati()


@app.post("/api/ai/cancel")
def ai_cancel(_csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..ai import jobs
    return {"cancelled": jobs.cancel_queued()}


# --- Studio: flashcard, tutor, quiz ---------------------------------------------

def _ai_call(fn, *args):
    """Errori di Claude → risposte HTTP leggibili dalla UI."""
    from ..ai.claude_runner import ClaudeError, RateLimited
    from ..study.session import SessionClosed
    try:
        return fn(*args)
    except RateLimited as e:
        raise HTTPException(429, str(e))
    except ClaudeError as e:
        raise HTTPException(502, str(e))
    except SessionClosed as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


_EXISTS = {"course": "courses", "thread": "tutor_threads", "quiz": "quizzes", "sim": "exam_sims",
           "session": "study_sessions", "topic": "study_topics"}
_LABEL = {"course": "Corso", "thread": "Conversazione", "quiz": "Quiz", "sim": "Simulazione", "session": "Sessione",
          "topic": "Argomento"}


def _need(kind: str, ident: int) -> None:
    """404 leggibile se l'id non esiste (prima: eccezione non gestita e 500 con la UI ferma)."""
    with session() as db:
        found = db.execute(f"SELECT 1 FROM {_EXISTS[kind]} WHERE id=?", (ident,)).fetchone()
    if not found:
        raise HTTPException(404, f"{_LABEL[kind]} non trovato/a")


@app.get("/api/flashcards/due")
def cards_due(course_id: int | None = None, limit: int = 50, token: str = Depends(get_current_token)):
    from ..study import flashcards
    return {"cards": flashcards.due_cards(course_id, limit), "stats": flashcards.stats(course_id)}


@app.get("/api/flashcards/stats")
def cards_stats(course_id: int | None = None, token: str = Depends(get_current_token)):
    from ..study import flashcards
    return flashcards.stats(course_id)


@app.post("/api/flashcards/import")
def cards_import(course_id: int | None = None, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import flashcards
    return {"added": flashcards.import_from_notes(course_id)}


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: int
    attempt_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,64}$")


@app.post("/api/flashcards/{card_id}/review")
def card_review(card_id: int, body: Review, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import flashcards
    if body.rating not in (1, 2, 3, 4):
        raise HTTPException(400, "rating 1-4")
    try:
        return flashcards.review(card_id, body.rating, body.attempt_id)
    except KeyError:
        raise HTTPException(404)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/flashcards/anki.tsv")
def cards_anki(course_id: int | None = None, token: str = Depends(get_current_token)):
    from ..study import flashcards
    return PlainTextResponse(flashcards.anki_tsv(course_id), media_type="text/tab-separated-values",
                             headers={"Content-Disposition": 'attachment; filename="studyhub_flashcard.txt"'})


class NewThread(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: int | None = None
    mode: str = "normale"


class TutorAsk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str


@app.get("/api/tutor/threads")
def tutor_threads(course_id: int | None = None, token: str = Depends(get_current_token)):
    from ..study import tutor
    return tutor.threads(course_id=course_id)


@app.post("/api/tutor/threads")
def tutor_new(body: NewThread, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import tutor
    return tutor.thread(tutor.new_thread(body.course_id, body.mode))


@app.get("/api/tutor/threads/{thread_id}")
def tutor_get(thread_id: int, token: str = Depends(get_current_token)):
    from ..study import tutor
    try:
        return tutor.thread(thread_id)
    except KeyError:
        raise HTTPException(404)


@app.post("/api/tutor/threads/{thread_id}/ask")
def tutor_ask(thread_id: int, body: TutorAsk, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import tutor
    if not body.question.strip():
        raise HTTPException(400, "Domanda vuota")
    _need("thread", thread_id)
    return _ai_call(tutor.ask, thread_id, body.question.strip()[:4000])


@app.delete("/api/tutor/threads/{thread_id}")
def tutor_delete(thread_id: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import tutor
    _need("thread", thread_id)
    return tutor.delete_thread(thread_id)


@app.get("/api/lectures/{lecture_id}/quizzes")
def lecture_quizzes(lecture_id: int, token: str = Depends(get_current_token)):
    from ..study import quiz
    return quiz.list_for_lecture(lecture_id)


class NewLectureQuiz(BaseModel):
    n: int | None = None


@app.post("/api/lectures/{lecture_id}/quiz")
def lecture_quiz_new(
    lecture_id: int,
    n: int | None = None,
    body: NewLectureQuiz | None = None,
    _csrf: None = Depends(csrf_protect),
    token: str = Depends(get_current_token),
):
    from ..study import quiz

    count = n if n is not None else body.n if body and body.n is not None else 10
    return _ai_call(quiz.generate, lecture_id, max(4, min(count, 20)))


@app.get("/api/quizzes/{quiz_id}")
def quiz_get(quiz_id: int, token: str = Depends(get_current_token)):
    from ..study import quiz
    try:
        return quiz.get(quiz_id)
    except KeyError:
        raise HTTPException(404)


@app.get("/api/quizzes/history/list")
def quiz_history(course_id: int | None = None, limit: int = 50, token: str = Depends(get_current_token)):
    from ..study import quiz
    return quiz.history(course_id, limit)


class Submit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list


@app.post("/api/quizzes/{quiz_id}/submit")
def quiz_submit(quiz_id: int, body: Submit, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import quiz
    _need("quiz", quiz_id)
    # answers è una lista non tipizzata: gli elementi malformati (stringhe, liste, float) vengono gestiti
    # dentro quiz.submit come risposte non date; qui ci assicuriamo solo che la struttura di base sia valida.
    if not isinstance(body.answers, list):
        raise HTTPException(400, "answers deve essere una lista di risposte")
    return _ai_call(quiz.submit, quiz_id, body.answers)


# --- Esami: calendario, profilo, simulazioni, piano ------------------------------

class NewExam(BaseModel):
    model_config = ConfigDict(extra="forbid")

    course_id: int
    date: str
    kind: str = "scritto"
    note: str | None = None


@app.get("/api/plan")
def plan(token: str = Depends(get_current_token)):
    from ..study import planner
    return planner.today_plan()


@app.post("/api/exams")
def exam_add(body: NewExam, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import exam
    _need("course", body.course_id)
    try:
        return {"id": exam.add_exam(body.course_id, body.date, body.kind, body.note)}
    except ValueError:
        raise HTTPException(400, "Data non valida (AAAA-MM-GG)")


@app.put("/api/exams/{exam_id}")
def exam_update(exam_id: int, body: NewExam, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import exam
    _need("course", body.course_id)
    try:
        updated = exam.update_exam(exam_id, body.course_id, body.date, body.kind, body.note)
    except ValueError:
        raise HTTPException(400, "Data non valida (AAAA-MM-GG)")
    if not updated:
        raise HTTPException(404, "Appello non trovato")
    return {"id": exam_id}


@app.delete("/api/exams/{exam_id}")
def exam_delete(exam_id: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import exam
    exam.delete_exam(exam_id)
    return {"ok": True}


@app.get("/api/courses/{course_id}/exam")
def course_exam(course_id: int, token: str = Depends(get_current_token)):
    from ..study import exam
    _need("course", course_id)
    prof = exam.get_profile(course_id)
    md = None
    if prof:
        with session() as db:
            folder = db.execute("SELECT folder FROM courses WHERE id=?", (course_id,)).fetchone()[0]
        mp = uni_path(folder) / "studio_ai" / "profilo_esame.md"
        md = mp.read_text(encoding="utf-8") if mp.exists() else None
    return {"profile": prof, "profile_md": md, "sims": exam.list_sims(course_id)}


class ProfileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


@app.post("/api/courses/{course_id}/exam/profile")
def course_exam_profile(course_id: int, body: ProfileRequest | None = None, force: bool = False, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import exam
    f = (body.force if body else False) or force
    return _ai_call(exam.build_profile, course_id, f)


@app.post("/api/courses/{course_id}/exam/sims")
def course_exam_sim(course_id: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import exam
    return _ai_call(exam.generate_sim, course_id)


@app.get("/api/courses/{course_id}/exam/sims")
def course_exam_sims_list(course_id: int, token: str = Depends(get_current_token)):
    from ..study import exam
    _need("course", course_id)
    return exam.list_sims(course_id)


@app.get("/api/sims/{sim_id}")
def sim_get(sim_id: int, token: str = Depends(get_current_token)):
    from ..study import exam
    try:
        return exam.get_sim(sim_id)
    except KeyError:
        raise HTTPException(404)


class SimSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[dict]
    elapsed_min: float | None = None
    submission_id: str | None = Field(default=None, min_length=1, max_length=128)


@app.post("/api/sims/{sim_id}/submit")
def sim_submit(sim_id: int, body: SimSubmit, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import exam
    _need("sim", sim_id)
    if not isinstance(body.answers, list):
        raise HTTPException(400, "answers deve essere una lista di risposte")
    return _ai_call(exam.grade_sim, sim_id, body.answers, body.elapsed_min, body.submission_id)


# --- StudyTok Feed (Shorts / Micro-Concetti verticali) --------------------------------

@app.get("/api/feed")
def get_feed(course_id: int | None = None, limit: int = 30, token: str = Depends(get_current_token)):
    """Restituisce le micro-card per StudyTok (Shorts format):
    argomenti prioritari con hook robotico, widget interattivo, audio clip o slide."""
    with session() as db:
        params = []
        where = ["c.active = 1", "c.passed = 0", "t.hidden = 0"]
        if course_id:
            where.append("t.course_id = ?")
            params.append(course_id)
        
        sql = f"""
            SELECT t.id, t.course_id, t.name, t.summary_md, t.weight,
                   t.lecture_id, t.t_start, t.doc_id, t.page,
                   c.fullname as course_fullname, c.shortname as course_shortname,
                   l.data as lesson_data, lec.title as lec_title
            FROM study_topics t
            JOIN courses c ON c.id = t.course_id
            LEFT JOIN study_lessons l ON l.topic_id = t.id AND l.status = 'pronta'
            LEFT JOIN lectures lec ON lec.id = t.lecture_id
            WHERE {" AND ".join(where)}
            ORDER BY (CASE WHEN l.data IS NOT NULL THEN 0 ELSE 1 END),
                     (CASE WHEN t.lecture_id IS NOT NULL THEN 0 ELSE 1 END),
                     RANDOM()
            LIMIT ?
        """
        params.append(limit)
        rows = db.execute(sql, params).fetchall()
        
        cards = []
        for r in rows:
            r = dict(r)
            les_data = {}
            if r["lesson_data"]:
                try:
                    les_data = json.loads(r["lesson_data"])
                except Exception:
                    pass
            
            hook = les_data.get("hook_robotica_md") or les_data.get("perche_md") or r["summary_md"] or ""
            widget = les_data.get("widget")
            arch = les_data.get("archetipo_esame")
            pcp = les_data.get("ponte_carta_penna")
            sniper = les_data.get("sniper_sbarramento")
            
            cname = r["course_shortname"] or r["course_fullname"].split("-")[0].replace("_Anno/", "").replace("1_Anno/", "").replace("2_Anno/", "").strip()
            
            cards.append({
                "id": f"short_{r['id']}",
                "topic_id": r["id"],
                "course_id": r["course_id"],
                "course_name": cname,
                "title": les_data.get("titolo") or r["name"],
                "hook_md": hook[:450] + ("..." if len(hook) > 450 else ""),
                "widget": widget if widget and widget.get("tipo") != "none" else None,
                "slide": {"doc_id": r["doc_id"], "page": r["page"]} if r["doc_id"] and r["page"] else None,
                "audio": {
                    "lecture_id": r["lecture_id"],
                    "start_s": int(r["t_start"]),
                    "lecture_title": r["lec_title"] or "Lezione registrata"
                } if r["lecture_id"] and r["t_start"] is not None else None,
                "exam_trick": arch.get("trucco_del_docente_md") if arch else None,
                "archetipo_nome": arch.get("nome_archetipo") if arch else None,
                "has_pcp": pcp is not None,
                "has_sniper": sniper is not None
            })
        return {"shorts": cards}


# --- Studia: corso → argomenti, sessioni guidate, prontezza ---------------------------

@app.get("/api/study")
def study_courses(token: str = Depends(get_current_token)):
    """I corsi attivi con la prontezza stimata, per la scelta del corso da studiare."""
    from ..study import bank, mastery
    from ..study.archetype import get_course_archetype
    with session() as db:
        rows = db.execute("""SELECT id, stage FROM courses WHERE active=1 AND folder IS NOT NULL
                             ORDER BY priority DESC, year_of_study DESC, fullname""").fetchall()
    stages = {r["id"]: r["stage"] for r in rows}
    out = []
    for cid in stages:
        ov, pr = mastery.overview(cid), bank.prepare_status(cid)
        nxt = next(((i + 1, t["name"]) for i, t in enumerate(ov["topics"]) if not t["learned"]), None)
        arch = get_course_archetype(cid, ov["course"]["fullname"])
        out.append({
            "id": cid, "name": ov["course"]["fullname"], "stage": stages[cid],
            "coverage": ov["coverage"], "tried_items": ov["tried_items"],
            "archetype_id": arch.archetype_id,
            "archetype_title": arch.title,
            "archetype_badge": arch.badge,
            "accent_color": arch.accent_color,
            "software_default": arch.software_default,
            "ready_exam": ov["ready_exam"], "exam": ov["exam"],
            "learned": sum(1 for t in ov["topics"] if t["learned"]), "next": nxt,
            "n_topics": len(ov["topics"]), "n_items": ov["n_items"], "due": ov["due"],
            "units": pr["units"], "running": pr["running"],
            "streak": ov.get("streak", 0), "best_streak": ov.get("best_streak", 0), "xp_total": ov.get("xp_total", 0), "xp_today": ov.get("xp_today", 0)
        })
    out.sort(key=lambda c: (c["n_items"] == 0 and not c["units"], c["exam"] is None))
    return out


@app.get("/api/fullrun")
def fullrun_status(token: str = Depends(get_current_token)):
    from .. import fullrun
    return fullrun.status()


# --- Primo avvio: login, corsi, elaborazione completa (senza terminale) -----------------

_login_proc: subprocess.Popen | None = None


@app.get("/api/setup")
def setup_status(token: str = Depends(get_current_token)):
    from .. import doctor, fullrun
    checks = doctor.checks()
    return {"checks": checks, "ready": all(c["ok"] for c in checks if c["required"]),
            "login_running": _login_proc is not None and _login_proc.poll() is None,
            "fullrun_running": fullrun.is_running()}


@app.post("/api/setup/login")
def setup_login(_limit: None = Depends(setup_rate_limit)):
    """Apre la finestra di Chromium per il login SSO: le credenziali le scrivi tu, lì."""
    global _login_proc
    if _login_proc is None or _login_proc.poll() is not None:
        _login_proc = subprocess.Popen([sys.executable, "-m", "studyhub.cli", "login"],
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"started": True}


@app.post("/api/setup/courses")
def setup_courses(_limit: None = Depends(setup_rate_limit)):
    from ..sync.auth import LoginRequired, get_session
    from ..sync.catalog import refresh_catalog
    from ..sync.moodle import Moodle
    try:
        m = Moodle(get_session(token_only_ok=True))
    except LoginRequired as e:
        raise HTTPException(400, str(e))
    try:
        entries = refresh_catalog(m)
    finally:
        m.close()
    return {"courses": len(entries), "active": sum(1 for e in entries if e.get("attivo"))}


@app.post("/api/setup/fullrun")
def setup_fullrun(_limit: None = Depends(setup_rate_limit)):
    """Avvia (o riprende) l'elaborazione completa in un processo a sé: continua anche chiudendo l'app."""
    from .. import fullrun
    from ..config import APP_DIR
    if not fullrun.is_running():
        subprocess.Popen(["wscript.exe", str(APP_DIR / "elabora_tutto.vbs")])
    return {"started": True}


@app.get("/api/study/{course_id}")
def study_overview(course_id: int, token: str = Depends(get_current_token)):
    from ..study import bank, mastery
    _need("course", course_id)
    return {**mastery.overview(course_id), "prepare": bank.prepare_status(course_id)}


class PrepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    limit: int | None = None


@app.post("/api/study/{course_id}/prepare")
def study_prepare(course_id: int, body: PrepareRequest | None = None, limit: int | None = None, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    """Avviato SOLO da un clic: analizza il materiale non ancora trasformato in domande."""
    from ..study import bank
    _need("course", course_id)
    lim = (body.limit if body else None) or limit
    return bank.start_prepare(course_id, lim)


@app.get("/api/study/{course_id}/scan")
def study_scan(course_id: int, token: str = Depends(get_current_token)):
    """Quante unità nuove ci sono (senza AI): serve a proporre l'aggiornamento dopo un sync."""
    from ..study import bank
    _need("course", course_id)
    res = bank.sync_units(course_id)
    return {**bank.prepare_status(course_id), "added": res["added"], "skipped": res["skipped"]}


@app.post("/api/study/{course_id}/prepare/stop")
def study_prepare_stop(course_id: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import bank
    bank.stop_prepare(course_id)
    return bank.prepare_status(course_id)


class NewSession(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes: int = 45
    focus_topic: int | None = None
    block_id: BlockId | None = None


@app.post("/api/study/{course_id}/sessions")
def study_session_start(course_id: int, body: NewSession, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import session as ss
    try:
        return ss.start(course_id, body.minutes, body.focus_topic, body.block_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/study/sessions/{sid}")
def study_session_get(sid: int, token: str = Depends(get_current_token)):
    from ..study import session as ss
    try:
        return ss.get(sid)
    except KeyError:
        raise HTTPException(404)


@app.get("/api/study/{course_id}/sessions/open")
def study_session_open(course_id: int, token: str = Depends(get_current_token)):
    """Sessione aperta più recente del corso; 204 senza corpo se non ce n'è (caso normale, non un errore)."""
    from ..study import session as ss
    _need("course", course_id)
    try:
        return ss.get_open(course_id)
    except KeyError:
        return Response(status_code=204)


@app.post("/api/study/sessions/{sid}/abandon")
def study_session_abandon(sid: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import session as ss
    try:
        return ss.abandon(sid)
    except KeyError:
        raise HTTPException(404, "Sessione non trovata.")


@app.post("/api/study/sessions/{sid}/seen/{idx}")
def study_session_seen(sid: int, idx: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import session as ss
    _need("session", sid)
    return _ai_call(ss.seen, sid, idx)


Confidence = Annotated[int, Field(ge=1, le=3)]
Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class Answer(BaseModel):
    idx: int
    choice: int | None = None
    text: str | None = None
    self_criteria: list[bool] | None = None
    self_score: float | None = None
    confidence: Confidence | None = None
    seconds: Seconds | None = None


@app.post("/api/study/sessions/{sid}/answer")
def study_session_answer(sid: int, body: Answer, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import session as ss
    _need("session", sid)
    return _ai_call(ss.answer, sid, body.idx, body.model_dump())


class PhotoAnswer(BaseModel):
    idx: int
    images: list[str]                 # data URL ridotti dal browser, come nell'esame
    text: str | None = None
    confidence: Confidence | None = None
    seconds: Seconds | None = None


@app.post("/api/study/sessions/{sid}/photo")
def study_session_photo(sid: int, body: PhotoAnswer, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    """Correzione da foto di una domanda della sessione: stesso percorso AI (coda/lock) dell'esame, l'esito conta come risposta."""
    from ..study import session as ss
    _need("session", sid)
    # Foto malformate devono essere intercettate subito: se images non è una lista di stringhe → 400 pulito.
    if not isinstance(body.images, list) or not all(isinstance(u, str) for u in body.images):
        raise HTTPException(400, "images deve essere una lista di data URL immagine")
    try:
        return _ai_call(ss.answer_photo, sid, body.idx, body.model_dump())
    except OverflowError as e:
        raise HTTPException(413, str(e))


class PdfPagesRequest(BaseModel):
    data_url: str
    max_pages: int = Field(default=4, ge=1, le=6)


@app.post("/api/vision/pdf-pages")
def pdf_pages(body: PdfPagesRequest, token: str = Depends(get_current_token), _csrf: None = Depends(csrf_protect)):
    try:
        return render_pdf_data_url(body.data_url, max_pages=body.max_pages)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OverflowError as e:
        raise HTTPException(413, str(e))


class PhoneBridgeSession(BaseModel):
    max_items: int = Field(default=4, ge=1, le=8)
    label: str | None = Field(default=None, max_length=120)


class PhoneBridgeLogin(BaseModel):
    next_path: str = "/"


def _phone_links(request: Request, path: str) -> list[dict]:
    hosts = phone_bridge.detect_reachable_hosts(request.url.port or 8765, request.url.hostname)
    return [{**host, "url": host["url"] + path} for host in hosts]


@app.post("/api/phone-bridge/sessions")
def phone_session_create(body: PhoneBridgeSession, request: Request, response: Response,
                         token: str = Depends(get_current_token), _csrf: None = Depends(csrf_protect)):
    bridge_id, secret = phone_bridge.create_session(body.max_items, body.label)
    response.headers.update(_PHONE_LINK_HEADERS)
    return {"bridge_id": bridge_id, "expires_in": phone_bridge.SESSION_TTL, "max_items": body.max_items,
            "urls": _phone_links(request, f"/scatta/{bridge_id}/{secret}")}


@app.get("/api/phone-bridge/sessions/{bridge_id}")
def phone_session_get(bridge_id: str, response: Response, after: int = Query(0, ge=0),
                      token: str = Depends(get_current_token)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return phone_bridge.get_session(bridge_id, after)
    except KeyError:
        raise HTTPException(404, "Sessione assente o scaduta.") from None


@app.delete("/api/phone-bridge/sessions/{bridge_id}")
def phone_session_delete(bridge_id: str, token: str = Depends(get_current_token),
                         _csrf: None = Depends(csrf_protect)):
    try:
        phone_bridge.close_session(bridge_id)
    except KeyError:
        raise HTTPException(404, "Sessione assente o scaduta.") from None
    return {"ok": True}


def _expired_phone_link() -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="it"><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width, initial-scale=1"><title>Link non disponibile</title>'
        '<h1>Link non disponibile</h1><p>Apri StudyHub sul PC per generarne uno nuovo.</p></html>',
        status_code=404, headers=_PHONE_LINK_HEADERS,
    )


@app.get("/scatta/{bridge_id}/{secret}", include_in_schema=False)
def phone_capture_page(bridge_id: str, secret: str):
    try:
        capture = phone_bridge.get_capture(bridge_id, secret)
    except KeyError:
        return _expired_phone_link()
    return HTMLResponse(phone_bridge.capture_html(capture), headers=_PHONE_LINK_HEADERS)


_MAX_UPLOAD_BODY = phone_bridge.MAX_UPLOAD_FILES * (4 * ((MAX_DECODED_BYTES + 2) // 3) + 128) + 1024


@app.post("/api/phone-bridge/public/{bridge_id}/{secret}/upload")
async def phone_capture_upload(bridge_id: str, secret: str, request: Request, previews: bool = False):
    try:
        remaining = phone_bridge.reserve_upload(bridge_id, secret, request.client.host if request.client else "")
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise ValueError("La richiesta deve contenere JSON.")
        payload = bytearray()
        async for part in request.stream():
            if len(payload) + len(part) > _MAX_UPLOAD_BODY:
                raise OverflowError("Invio troppo grande.")
            payload.extend(part)
        try:
            body = json.loads(payload)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            raise ValueError("La richiesta deve contenere JSON valido.") from None
        files = body.get("files") if isinstance(body, dict) else None
        if (not isinstance(files, list) or not 1 <= len(files) <= phone_bridge.MAX_UPLOAD_FILES
                or not all(isinstance(url, str) for url in files)):
            raise ValueError(f"Invia da 1 a {phone_bridge.MAX_UPLOAD_FILES} immagini o PDF.")
        result = await run_in_threadpool(phone_bridge.upload, bridge_id, secret, files, remaining, previews=previews)
        return JSONResponse(result, headers=_PHONE_LINK_HEADERS)
    except KeyError:
        raise HTTPException(404, "Sessione assente o scaduta.", headers=_PHONE_LINK_HEADERS) from None
    except phone_bridge.UploadRateLimited as e:
        raise HTTPException(429, str(e), headers=_PHONE_LINK_HEADERS)
    except ValueError as e:
        raise HTTPException(400, str(e), headers=_PHONE_LINK_HEADERS)
    except OverflowError as e:
        raise HTTPException(413, str(e), headers=_PHONE_LINK_HEADERS)


@app.post("/api/phone-bridge/login-code")
def phone_login_create(body: PhoneBridgeLogin, request: Request, response: Response,
                       token: str = Depends(get_current_token), _csrf: None = Depends(csrf_protect)):
    code = phone_bridge.create_login(body.next_path)
    response.headers.update(_PHONE_LINK_HEADERS)
    return {"expires_in": phone_bridge.LOGIN_TTL, "urls": _phone_links(request, f"/collega/{code}")}


@app.get("/collega/{code}", include_in_schema=False)
def phone_login_consume(code: str):
    try:
        next_path = phone_bridge.consume_login(code)
    except KeyError:
        return _expired_phone_link()
    response = RedirectResponse(next_path, status_code=303, headers=_PHONE_LINK_HEADERS)
    response.set_cookie("api_token", phone_bridge.create_mobile_token(), httponly=True, samesite="lax",
                        max_age=phone_bridge.MOBILE_TOKEN_TTL, path="/")
    return response


class Reveal(BaseModel):
    confidence: Confidence | None = None
    seconds: Seconds | None = None


@app.post("/api/study/sessions/{sid}/reveal/{idx}")
def study_session_reveal(sid: int, idx: int, body: Reveal | None = None, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import session as ss
    _need("session", sid)
    reveal = body or Reveal()
    return _ai_call(ss.reveal, sid, idx, reveal.confidence, reveal.seconds)


@app.post("/api/study/sessions/{sid}/finish")
def study_session_finish(sid: int, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import session as ss
    _need("session", sid)
    return _ai_call(ss.finish, sid)


class Chapter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chapter: str
    exclude: bool = True


@app.post("/api/study/{course_id}/chapters")
def study_chapter(course_id: int, body: Chapter, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    """Escludi (o rimetti) un capitolo che non devi studiare, es. la parte di Analisi 1 già superata."""
    with session() as db:
        n = db.execute("""UPDATE study_topics SET hidden=? WHERE course_id=? AND chapter=? AND hidden IN (0, 2)""",
                       (2 if body.exclude else 0, course_id, body.chapter)).rowcount
    return {"topics": n}


@app.get("/api/study/{course_id}/chapters")
def study_chapters(course_id: int, token: str = Depends(get_current_token)):
    """Capitoli del corso con argomenti, padronanza e peso, per la mappa reale (FE-002)."""
    from ..study import mastery
    _need("course", course_id)
    ov = mastery.overview(course_id)
    chapters: dict[str, dict] = {}
    for t in ov["topics"]:
        ch = chapters.setdefault(t.get("chapter") or "Senza titolo", {
            "name": t.get("chapter") or "Senza titolo",
            "topics": 0, "weight_sum": 0, "m_sum": 0.0, "m_exam_sum": 0.0,
        })
        ch["topics"] += 1
        ch["weight_sum"] += t["weight"]
        ch["m_sum"] += t["weight"] * t["m"]
        ch["m_exam_sum"] += t["weight"] * t["m_exam"]
    out = []
    for ch in chapters.values():
        ch["mastery"] = round(ch["m_sum"] / ch["weight_sum"], 3) if ch["weight_sum"] else 0.0
        ch["mastery_exam"] = round(ch["m_exam_sum"] / ch["weight_sum"], 3) if ch["weight_sum"] else 0.0
        ch["weight"] = ch["weight_sum"]
        del ch["weight_sum"], ch["m_sum"], ch["m_exam_sum"]
        out.append(ch)
    out.sort(key=lambda c: c["name"])
    return out


@app.get("/api/study/{course_id}/chapters/excluded")
def study_chapters_excluded(course_id: int, token: str = Depends(get_current_token)):
    with session() as db:
        return [r[0] for r in db.execute("""SELECT chapter FROM study_topics WHERE course_id=? AND hidden=2
                                            GROUP BY chapter ORDER BY MIN(position)""", (course_id,))]


@app.get("/api/lectures/{lecture_id}/topics")
def lecture_topics(lecture_id: int, token: str = Depends(get_current_token)):
    """Gli argomenti di Studia nati da questa lezione registrata (per passare dal video alla lezione interattiva)."""
    with session() as db:
        return [dict(r) for r in db.execute(
            """SELECT DISTINCT t.id, t.name, l.completed_at AS learned, COALESCE(t.position, 1000000) AS pos
               FROM study_topics t JOIN study_items i ON i.topic_id=t.id JOIN study_units u ON u.id=i.unit_id
               LEFT JOIN study_lessons l ON l.topic_id=t.id
               WHERE u.kind='lezione' AND u.ref_id=? AND t.hidden=0 ORDER BY pos""", (lecture_id,))]


@app.get("/api/lectures/{lecture_id}/guided")
def lecture_guided(lecture_id: int, token: str = Depends(get_current_token)):
    """Lezione guidata (momenti chiave, lavagna, quaderno, voce) o lo stato della sua preparazione."""
    from ..ai import guided
    _lecture(lecture_id)
    return guided.get(lecture_id)


@app.post("/api/lectures/{lecture_id}/guided/prepare")
def lecture_guided_prepare(lecture_id: int, token: str = Depends(get_current_token), _csrf: None = Depends(csrf_protect)):
    from ..ai import guided
    from ..ai.lecture_notes import existing
    _lecture(lecture_id)
    if not existing(lecture_id):
        raise HTTPException(409, "Questa lezione non ha ancora gli appunti AI: la lezione guidata parte da quelli.")
    guided.request(lecture_id)
    return guided.get(lecture_id)


class GuidedCheckWork(BaseModel):
    moment_idx: int = Field(ge=0)
    images: list[str] = Field(default_factory=list)
    text: str | None = None


@app.post("/api/lectures/{lecture_id}/guided/check-work")
def lecture_guided_check_work(lecture_id: int, body: GuidedCheckWork, token: str = Depends(get_current_token),
                             _csrf: None = Depends(csrf_protect)):
    from ..ai import guided

    try:
        return _ai_call(guided.check_quaderno, lecture_id, body.moment_idx, body.images, body.text)
    except KeyError:
        raise HTTPException(404, "Lezione guidata assente.") from None
    except OverflowError as e:
        raise HTTPException(413, str(e))


@app.get("/api/study/topics/{topic_id}/lesson")
def study_lesson(topic_id: int, token: str = Depends(get_current_token)):
    """Legge la lezione interattiva o lo stato della preparazione già richiesta."""
    from ..study import lesson
    try:
        return lesson.get(topic_id)
    except KeyError:
        raise HTTPException(404)


@app.post("/api/study/topics/{topic_id}/lesson/prepare")
def study_lesson_prepare(topic_id: int, token: str = Depends(get_current_token), _csrf: None = Depends(csrf_protect)):
    from ..study import lesson
    _need("topic", topic_id)
    lesson.request([topic_id])
    return lesson.get(topic_id)


@app.post("/api/study/topics/{topic_id}/lesson/done")
def study_lesson_done(
    topic_id: int, token: str = Depends(get_current_token), _csrf: None = Depends(csrf_protect),
):
    from ..study import lesson
    _need("topic", topic_id)
    lesson.complete(topic_id)
    return {"ok": True}


class Ask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = ""
    context: str = ""
    mode: str = "domanda"   # domanda | altro_modo


@app.post("/api/study/topics/{topic_id}/ask")
def study_ask(topic_id: int, body: Ask, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import lesson
    _need("topic", topic_id)
    return {"answer_md": _ai_call(lesson.ask, topic_id, body.question, body.context, body.mode)}


@app.post("/api/study/{course_id}/lessons/prefetch")
def study_prefetch(course_id: int, n: int = 4, _csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from ..study import lesson
    return {"topics": lesson.prefetch(course_id, max(1, min(n, 40)))}


@app.get("/api/study/topics/{topic_id}")
def study_topic(topic_id: int, token: str = Depends(get_current_token)):
    with session() as db:
        t = db.execute("SELECT * FROM study_topics WHERE id=?", (topic_id,)).fetchone()
        if not t:
            raise HTTPException(404)
        units = [dict(r) for r in db.execute(
            """SELECT DISTINCT u.kind, u.ref_id, u.title, u.page_from FROM study_items i
               JOIN study_units u ON u.id=i.unit_id WHERE i.topic_id=?""", (topic_id,))]
    return {**dict(t), "units": units}


@app.get("/api/courses/{course_id}/archetype")
def get_course_archetype_api(course_id: int, token: str = Depends(get_current_token)):
    """Restituisce il profilo didattico adattivo, il formato esame e le strategie per il corso."""
    from dataclasses import asdict
    from ..study.archetype import get_course_archetype
    with session() as db:
        course = db.execute("SELECT fullname FROM courses WHERE id=?", (course_id,)).fetchone()
        name = course[0] if course else ""
    return asdict(get_course_archetype(course_id, name))


@app.get("/api/courses/{course_id}/moodle-strategy")
def get_course_moodle_strategy_api(course_id: int, token: str = Depends(get_current_token)):
    """Restituisce la strategia adattiva di download e classificazione dei materiali Moodle per il corso."""
    from dataclasses import asdict
    from ..study.moodle_strategy import evaluate_course_moodle_strategy
    return asdict(evaluate_course_moodle_strategy(course_id))


def _generate_script_m(topic_name: str, widget: dict | None, lab: dict | None) -> str:
    """Genera sempre uno script MATLAB/Octave valido, pulito ed eseguibile."""
    wtype = (widget or {}).get("tipo", "none")
    wtit = (widget or {}).get("titolo") or (lab or {}).get("titolo") or topic_name
    winst = (widget or {}).get("istruzioni", "")
    code = (
        f"% ===================================================================\n"
        f"% StudyHub MATLAB / GNU Octave Simulation Script\n"
        f"% Argomento: {topic_name}\n"
        f"% Laboratorio: {wtit}\n"
        f"% ===================================================================\n\n"
        f"clear; clc; close all;\n\n"
        f"fprintf('=== Simulazione StudyHub: {wtit} ===\\n\\n');\n\n"
    )
    if lab and lab.get("codice") and ("%" in lab["codice"] or "function" in lab["codice"]):
        code += lab["codice"]
    elif wtype == "linear_2d":
        code += (
            "% Matrice di trasformazione A e vettori di base trasformati\n"
            "A = [1.5, 0.5; 0.2, 1.2];\n"
            "fprintf('Matrice di trasformazione A:\\n'); disp(A);\n"
            "detA = det(A);\n"
            "fprintf('Determinante (variazione orientata delle aree): %.4f\\n', detA);\n"
            "[V, D] = eig(A);\n"
            "fprintf('Autovalori:\\n'); disp(diag(D));\n"
            "figure('Name', 'Studio Trasformazioni Lineari 2D');\n"
            "grid on; hold on; axis equal;\n"
            "quiver(0, 0, 1, 0, 'r', 'LineWidth', 2, 'DisplayName', 'i_hat');\n"
            "quiver(0, 0, 0, 1, 'b', 'LineWidth', 2, 'DisplayName', 'j_hat');\n"
            "quiver(0, 0, A(1,1), A(2,1), 'r--', 'LineWidth', 2, 'DisplayName', 'T(i_hat)');\n"
            "quiver(0, 0, A(1,2), A(2,2), 'b--', 'LineWidth', 2, 'DisplayName', 'T(j_hat)');\n"
            "legend show; title(sprintf('Trasformazione Lineare (det=%.2f)', detA));\n"
        )
    elif wtype == "pole_zero":
        code += (
            "s = tf('s');\n"
            "G = 1 / (s^2 + 1.2*s + 2);\n"
            "figure('Name', 'Poli e Zeri'); pzmap(G); grid on;\n"
            "figure('Name', 'Risposta al gradino'); step(G); grid on;\n"
        )
    else:
        code += (
            f"% Istruzioni: {winst}\n"
            f"fprintf('Simulazione completata con successo.\\n');\n"
        )
    return code


@app.get("/api/study/topics/{topic_id}/artifact")
def study_topic_artifact(topic_id: int, token: str = Depends(get_current_token)):
    """Scarica il file di laboratorio pratico (es. .m per MATLAB, .c per C/POSIX, .py per Python, .cir per SPICE, .tex per Matematica)."""
    from ..study import lesson
    from ..study.archetype import get_course_archetype
    try:
        out = lesson.get(topic_id)
    except KeyError:
        raise HTTPException(404, "Argomento non trovato")
    
    L = out.get("lesson") or {}
    lab = L.get("laboratorio_pratico")
    widget = L.get("widget")
    
    course_id = out["topic"]["course_id"]
    arch = get_course_archetype(course_id)
    
    code = None
    if lab and lab.get("codice"):
        code = lab["codice"]
    elif widget and widget.get("tipo") and widget.get("tipo") != "none":
        wtit = widget.get("titolo", out["topic"]["name"])
        winst = widget.get("istruzioni", "")
        if arch.file_extension == ".m":
            code = _generate_script_m(out["topic"]["name"], widget, lab)
        elif arch.file_extension == ".cir":
            code = (
                f"* StudyHub SPICE Netlist\n"
                f"* Topic: {out['topic']['name']}\n"
                f"* Title: {wtit}\n"
                f"VCC 1 0 DC 15\n"
                f"VEE 2 0 DC -15\n"
                f"VIN 3 0 SIN(0 1 1kHz)\n"
                f"R1 3 4 10k\n"
                f"RF 4 5 100k\n"
                f".tran 0.01ms 5ms\n"
                f".end\n"
            )
        else:
            code = (
                f"# StudyHub Simulation Script\n"
                f"# Topic: {out['topic']['name']}\n"
                f"# Title: {wtit}\n"
                f"# Instructions: {winst}\n\n"
                f"print('StudyHub Interactive Lab: {wtit}')\n"
            )

    if not code:
        raise HTTPException(404, "Nessun laboratorio pratico disponibile per questo argomento")
    
    filename = f"lab_{arch.archetype_id.lower()}_topic_{topic_id}{arch.file_extension}"
    return PlainTextResponse(code, media_type=arch.mime_type,
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/study/topics/{topic_id}/script.m")
def study_topic_script_m(topic_id: int, token: str = Depends(get_current_token)):
    """Scarica lo script MATLAB dell'argomento (.m), pronto per l'esecuzione in MATLAB/Octave."""
    from ..study import lesson
    try:
        out = lesson.get(topic_id)
    except KeyError:
        raise HTTPException(404, "Argomento non trovato")
    L = out.get("lesson") or {}
    code = _generate_script_m(out["topic"]["name"], L.get("widget"), L.get("laboratorio_pratico"))
    filename = f"lab_topic_{topic_id}.m"
    return PlainTextResponse(code, media_type="text/x-matlab",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# --- Export e novità ---------------------------------------------------------------

def _download(path: Path, media_type: str) -> FileResponse:
    return FileResponse(path, media_type=media_type, filename=path.name)


@app.get("/api/lectures/{lecture_id}/notes.pdf")
def lecture_notes_pdf(lecture_id: int, token: str = Depends(get_current_token)):
    from .. import export
    return _download(_ai_call(export.lecture_pdf, lecture_id), "application/pdf")


@app.get("/api/courses/{course_id}/dispensa.pdf")
def course_dispensa(course_id: int, token: str = Depends(get_current_token)):
    from .. import export
    _need("course", course_id)
    return _download(_ai_call(export.course_pdf, course_id), "application/pdf")


@app.get("/api/flashcards/anki.apkg")
def cards_apkg(course_id: int | None = None, token: str = Depends(get_current_token)):
    from .. import export
    return _download(_ai_call(export.anki_apkg, course_id), "application/octet-stream")


@app.get("/api/notifications")
def notifications(token: str = Depends(get_current_token)):
    from .. import notify
    return notify.unread()


@app.post("/api/notifications/read")
def notifications_read(_csrf: None = Depends(csrf_protect), token: str = Depends(get_current_token)):
    from .. import notify
    notify.mark_read()
    return {"ok": True}


NO_CACHE = {"Cache-Control": "no-cache"}  # il browser ricontrolla sempre: dopo un aggiornamento vedi subito la nuova versione


def _ui_version() -> str:
    page = ui_dist_path() / "index.html"
    return str(int(page.stat().st_mtime)) if page.is_file() else ""


_clients: dict[str, dict] = {}


@app.get("/api/csrf")
def get_csrf(request: Request, response: Response):
    """Restituisce il token CSRF e assicura che il cookie CSRF sia presente.
    Per richieste da loopback locale (127.0.0.1/localhost), assicura anche il cookie api_token."""
    if _can_bootstrap_ui_cookie(request) and "api_token" not in request.cookies:
        _with_ui_cookie(response)
    return {"csrf_token": request.state.csrf_token}


@app.get("/api/version")
def ui_version(request: Request, v: str | None = None, token: str = Depends(get_current_token)):
    """La pagina lo confronta con la sua: se l'app è cambiata si ricarica da sola.
    Annota anche quale versione sta girando in ogni finestra (diagnostica: /api/version/clients)."""
    if v:
        ua = request.headers.get("user-agent", "")[:120]
        _clients[ua] = {"version": v, "seen": datetime.now().isoformat(timespec="seconds")}
    return {"ui": _ui_version()}


@app.get("/api/version/clients")
def ui_clients(token: str = Depends(get_current_token)):
    return {"server": _ui_version(), "clients": _clients}


def _with_ui_cookie(response: Response) -> Response:
    response.set_cookie("api_token", get_or_create_api_token(), httponly=True, samesite="lax", path="/")
    return response


MISSING_UI_HTML = """<!doctype html>
<html lang="it"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>StudyHub: interfaccia da installare</title>
<style>body{font-family:system-ui,sans-serif;max-width:40rem;margin:4rem auto;padding:0 1rem;line-height:1.5}
code{background:#eee;padding:.1rem .3rem;border-radius:.25rem}</style></head>
<body><h1>Interfaccia di StudyHub non installata</h1>
<p>Il server funziona, ma manca la build dell'interfaccia (<code>studyhub-frontend/dist</code>).</p>
<p>Esegui <code>installa.ps1</code> nella cartella di StudyHub (oppure <code>npm run build</code> in
<code>studyhub-frontend</code>), poi ricarica questa pagina.</p></body></html>"""


@lru_cache(maxsize=1)
def _warn_missing_ui(dist: Path) -> None:
    logging.getLogger(__name__).warning("Build React assente in %s: esegui installa.ps1", dist)


app.include_router(study_router)


@app.api_route("/{rel:path}", methods=["GET", "HEAD"], include_in_schema=False)
def index(request: Request, rel: str):
    section = rel.partition("/")[0].lower()
    if section in {"api", "media", "video", "collega", "scatta"} or "\\" in rel:
        raise HTTPException(404)

    dist = ui_dist_path()
    entrypoint = (dist / "index.html").resolve()
    if entrypoint.is_relative_to(dist) and entrypoint.is_file():
        _warn_missing_ui.cache_clear()
        target = (dist / rel).resolve()
        if not target.is_relative_to(dist):
            raise HTTPException(404)
        if target != entrypoint and target.is_file():
            headers = {"Cache-Control": "public, max-age=31536000, immutable"} if section == "assets" else NO_CACHE
            return FileResponse(target, headers=headers)
        if section != "assets" and rel != "favicon.png":
            response = FileResponse(entrypoint, headers=NO_CACHE)
            if _can_bootstrap_ui_cookie(request):
                return _with_ui_cookie(response)
            return response
    elif section != "assets" and "." not in rel.rpartition("/")[2]:
        _warn_missing_ui(dist)
        return HTMLResponse(MISSING_UI_HTML, status_code=503, headers=NO_CACHE)

    if rel == "favicon.png" and (STATIC / "favicon.png").is_file():
        return FileResponse(STATIC / "favicon.png")
    raise HTTPException(404)
