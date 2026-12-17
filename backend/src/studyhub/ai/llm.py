"""Un'unica funzione per le chiamate AI "da studio", con tre provider in cascata:

- Local LLM Cluster (PC Fisso Linux Qwen3.6-35B-A3B / Laptop via Cavo Diretto, LAN, Tailscale o Proxy):
  zero costi, 100% offline, privacy totale e velocità locale (~13 tok/s).
- Gemini (Google AI Pro) tramite la CLI di Antigravity (`agy`): domande, correzioni, schede.
  Ha una quota ampia, quindi si usa per i lavori frequenti e lascia libera la finestra di Claude.
- Claude (Pro) tramite claude_runner: Sonnet/Haiku, mai Opus. Fa da riserva se Gemini non risponde
  e resta il motore degli appunti delle lezioni (lì servono le immagini delle pagine scritte a mano).

`agy` è un agente con strumenti: gira in una cartella vuota, in sandbox, e il prompt gli dice di
rispondere direttamente. Il testo arriva da stdin (stream-json), non dalla riga di comando: gli
appunti superano il limite di 32 KB di Windows.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from ..config import LOCAL_DIR, settings, get_local_llm_key
from ..filelock import LockTimeout, file_lock
from . import codex_runner
from .claude_runner import ClaudeError, RateLimited, run as claude_run
from .privacy import CLAUDE_SUBSCRIPTION_KINDS, check_external_allowed, log_provider_selection
from .prompt import Prompt

AGY_CWD = LOCAL_DIR / "agy-cwd"
AGY_TIMEOUT_S = 8 * 60
GEMINI_MODELS = {"veloce": "gemini-3.8-flash-low", "accurato": "gemini-3.8-flash-high"}
CLAUDE_MODELS = {"veloce": "haiku", "accurato": "sonnet"}

# --- Scoperta dell'LLM locale -------------------------------------------------------------------
# Due macchine possono servire il modello:
#  - il laptop Windows: router llama.cpp su 127.0.0.1:8080 (API OpenAI su /v1, modello "local", niente
#    chiave; il modello si carica alla prima richiesta, quindi la prima risposta può tardare 20-30 s);
#  - il PC fisso: 100.69.165.69 (Tailscale) o 10.10.10.1 (cavo diretto), porta 8080 con chiave
#    e 8081 (backend senza router).
# Ordine: l'indirizzo scelto da te (config/variabile d'ambiente), poi questa stessa macchina, poi il cavo,
# poi Tailscale e LAN. Su ogni macchina quindi vince il modello più vicino; se cade si passa al successivo.
LOCAL_CANDIDATES = (
    "http://127.0.0.1:8080",
    "http://10.10.10.1:8080",
    "http://10.10.10.1:8081",
    "http://100.69.165.69:8080",
    "http://192.168.10.12:8080",
    "http://127.0.0.1:8081",
    "http://100.69.165.69:8081",
    "http://192.168.10.12:8081",
)
FALLBACK_LOCAL_URL = "http://100.69.165.69:8080"   # ultima spiaggia se nessun controllo di salute risponde
_LOCAL_AUTH_URLS = frozenset(
    url for url in (*LOCAL_CANDIDATES, FALLBACK_LOCAL_URL) if url.endswith(":8080")
)
LOCAL_MODEL = "local"                              # alias del router Windows; il router Linux lo mappa su Qwen 35B
HEALTH_TIMEOUT_S = 1.0                             # controllo di salute: breve, i candidati si provano in parallelo
CACHE_OK_S = 300.0                                 # un candidato sano resta valido 5 minuti (o fino al primo errore)
CACHE_NONE_S = 15.0                                # "nessuno risponde" si ricontrolla presto
LOCAL_TIMEOUT_S = 600                              # alias storico: se riassegnato a un valore diverso da 600 vince (vedi local_timeout_s)
_LOCAL_TIMEOUT_SENTINELLA = 600
LOCAL_TIMEOUT_DEFAULT_S = 1200                     # generazioni lunghe: timeout di lettura (35B su 1 slot)
MAX_LOCAL_ATTEMPTS = 3

# --- GPU Modal (server vLLM nostro, decisione 27/11/2026) ----------------------------------------
# Container nostro su GPU in affitto: nessun fornitore di modelli di mezzo, nessun log delle richieste.
# Per la privacy vale come «GPU privata»: ammesso anche il materiale dei corsi con OCR, ma MAI i job privati
# (trascrizioni, appunti personali, voti...) né testi con dati sensibili. Costa crediti: in «auto» entra solo con
# `modal_in_auto: true`; di solito si usa con `studyhub turbo` (ai_provider=modal nel solo processo).
MODAL_TIMEOUT_S = 1800                 # la risposta può arrivare dopo vari redirect 303 da 150 s di Modal
MODAL_WORKERS_DEFAULT = 12             # vLLM regge decine di richieste insieme
SOLO_LOCALE = "SOLO_LOCALE: "          # prefisso dell'errore con modal_only quando la privacy esclude Modal
MODAL_MODEL_DEFAULT = "qwen38-27b"     # banco prova 27/11: miglior open (6,0 vs Gemini 7,8)

_cache: dict = {"url": None, "at": -1e9, "ttl": 0.0, "candidates": ()}
_cache_lock = threading.Lock()
_auth_failed: set[str] = set()     # server che rispondono 401/403: chiave mancante o sbagliata (per doctor)
_vision: dict[str, tuple[float, bool | None]] = {}   # server -> (quando, supporta le immagini?)
_server_models: dict[tuple[str, str], tuple[float, str | None]] = {}


def _now() -> float:
    return time.monotonic()


def get_local_llm_model() -> str:
    return os.environ.get("STUDYHUB_LLM_MODEL") or str(settings.extra.get("local_llm_model") or LOCAL_MODEL)


def _norm(url: str) -> str:
    """'http://host:8080/v1/' e 'http://host:8080' sono lo stesso server."""
    url = url.strip().rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3].rstrip("/")
    return url


def configured_local_llm_url() -> str | None:
    custom = os.environ.get("STUDYHUB_LOCAL_LLM") or settings.extra.get("local_llm_url")
    return (_norm(str(custom)) or None) if custom else None


def local_llm_candidates() -> list[str]:
    custom = configured_local_llm_url()
    return list(dict.fromkeys((custom, *LOCAL_CANDIDATES) if custom else LOCAL_CANDIDATES))


def _auth_headers(base: str) -> dict:
    """La chiave vale per le porte 8080 (router con chiave); il backend 8081 non la vuole."""
    if base not in _LOCAL_AUTH_URLS:
        return {}
    key = get_local_llm_key()
    return {"Authorization": f"Bearer {key}"} if key else {}


def _local_request(base: str, path: str, **kwargs) -> urllib.request.Request:
    req = urllib.request.Request(base + path, **kwargs)
    for name, value in _auth_headers(base).items():
        req.add_unredirected_header(name, value)
    return req


def _probe(base: str) -> bool:
    """Controllo di salute: /health, e se il server non lo espone /v1/models. Timeout breve."""
    _auth_failed.discard(base)
    for path in ("/health", "/v1/models"):
        try:
            req = _local_request(base, path)
            with urllib.request.urlopen(req, timeout=HEALTH_TIMEOUT_S) as r:
                if r.status == 200:
                    return True
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                _auth_failed.add(base)
                return False
            if e.code == 404:
                continue  # niente /health: provo /v1/models
            return False
        except Exception:
            return False
    return False


def local_llm_auth_failures() -> list[str]:
    """Server raggiunti ma che hanno rifiutato la chiave (o la richiedono e non c'è)."""
    return sorted(_auth_failed)


def invalidate_local_llm(url: str | None = None) -> None:
    """Dimentica il candidato in cache (se `url` è dato, solo se è proprio quello)."""
    with _cache_lock:
        if url is None or _cache["url"] == _norm(url):
            _cache.update(url=None, at=-1e9, ttl=0.0)
        for key in list(_server_models):
            if url is None or key[0] == _norm(url):
                _server_models.pop(key, None)


def get_local_llm_url(exclude: tuple | list = ()) -> str | None:
    """Primo server sano nell'ordine di priorità, con risultato in cache.

    I candidati si controllano in parallelo (attesa massima ~HEALTH_TIMEOUT_S anche con più macchine spente),
    poi si sceglie in ordine di priorità. `exclude`: server appena caduti durante una richiesta.
    """
    skip = {_norm(u) for u in exclude}
    candidates = tuple(local_llm_candidates())
    with _cache_lock:
        url = _cache["url"]
        fresh = candidates == _cache["candidates"] and _now() - _cache["at"] < _cache["ttl"]
    if fresh and (url is None or url not in skip):
        return url
    cands = [c for c in candidates if c not in skip]
    found = None
    if cands:
        pool = ThreadPoolExecutor(max_workers=len(cands), thread_name_prefix="llm-health")
        try:
            futures = [pool.submit(_probe, c) for c in cands]
            for cand, fut in zip(cands, futures):
                if fut.result():
                    found = cand
                    break
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    with _cache_lock:
        _cache.update(url=found, at=_now(), ttl=CACHE_OK_S if found else CACHE_NONE_S, candidates=candidates)
    return found


@dataclass
class LLMResult:
    data: dict
    provider: str      # local | gemini | claude | modal | codex
    model: str
    duration_s: float
    images_sent: int = 0   # foto davvero consegnate a un modello con vista (0 = nessuna letta)
    usage: dict | None = None

def _check_local() -> bool:
    return get_local_llm_url() is not None


def _agy_exe() -> str | None:
    exe = shutil.which("agy")
    if exe:
        return exe
    p = Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe"
    return str(p) if p.exists() else None


def provider_order() -> list[str]:
    """config.yaml → ai_provider: auto, local, gemini o claude. Auto prova locale, Gemini e Claude."""
    pref = (settings.extra.get("ai_provider") or "auto").lower()
    if pref == "local":
        return ["local"]
    if pref == "claude":
        return ["claude"]
    if pref == "gemini":
        return ["gemini"]
    if pref == "modal":
        return ["modal"] if modal_configured() else ["local"]

    chain = []
    if _check_local():
        chain.append("local")
    if settings.extra.get("modal_in_auto") and modal_configured():
        chain.append("modal")
    if _agy_exe():
        chain.append("gemini")
    chain.append("claude")
    return chain


class NoVision(ClaudeError):
    """Nessun server locale raggiungibile sa leggere le immagini."""


class VisionBlockedByPrivacy(NoVision):
    """La policy richiede la visione locale, al momento indisponibile."""


class _HostDown(Exception):
    """Il server non risponde (rete, 5xx, chiave rifiutata): vale la pena provare un'altra macchina."""


class _BadRequest(ClaudeError):
    """HTTP 400 dal server locale (es. schema non convertibile in grammatica)."""


MAX_TOKENS_CAP = 16384
_schema_rifiutati: set[str] = set()   # hash degli schemi che il server ha rifiutato con 400: si usa json_object


def _schema_key(schema: dict) -> str:
    return hashlib.sha256(json.dumps(schema, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _post_json(base: str, payload: dict, schema: dict, has_images: bool = False) -> dict:
    """_post_chat con schema JSON vincolato (grammatica) e gestione delle risposte troncate.
    400 con lo schema: si ripiega UNA volta su json_object e lo si ricorda. finish_reason "length": si riprova
    una volta con max_tokens doppio (tetto 16384); ancora troncata -> ClaudeError (si passa al provider dopo)."""
    key = _schema_key(schema)
    payload = dict(payload)
    if key in _schema_rifiutati:
        payload["response_format"] = {"type": "json_object"}
    else:
        payload["response_format"] = {"type": "json_schema",
                                      "json_schema": {"name": "risposta", "schema": schema, "strict": True}}
    try:
        res = _post_chat(base, payload, has_images)
    except _BadRequest:
        if payload["response_format"]["type"] != "json_schema":
            raise
        _schema_rifiutati.add(key)
        payload["response_format"] = {"type": "json_object"}
        res = _post_chat(base, payload, has_images)
    if _finish_reason(res) == "length":
        prima = int(payload.get("max_tokens") or 5120)
        payload["max_tokens"] = min(prima * 2, MAX_TOKENS_CAP)
        if payload["max_tokens"] > prima:  # già al tetto: riprovare darebbe la stessa troncatura
            res = _post_chat(base, payload, has_images)
        if _finish_reason(res) == "length":
            raise ClaudeError(f"Local LLM error: risposta troncata da {base} anche con max_tokens={payload['max_tokens']}")
    return res


def _finish_reason(res: dict) -> str | None:
    ch = (res.get("choices") or [{}])[0]
    return ch.get("finish_reason") if isinstance(ch, dict) else None


def local_timeout_s() -> float:
    """Timeout del server locale: env STUDYHUB_LOCAL_LLM_TIMEOUT > costante LOCAL_TIMEOUT_S riassegnata >
    config.yaml local_llm_timeout_s > 1200."""
    def _num(v) -> float | None:
        try:
            n = float(v)
        except (TypeError, ValueError):
            return None
        return n if n > 0 else None
    n = _num(os.environ.get("STUDYHUB_LOCAL_LLM_TIMEOUT"))
    if n is None and LOCAL_TIMEOUT_S != _LOCAL_TIMEOUT_SENTINELLA:
        n = _num(LOCAL_TIMEOUT_S)
    if n is None:
        n = _num(settings.extra.get("local_llm_timeout_s"))
    return n if n is not None else float(LOCAL_TIMEOUT_DEFAULT_S)


def _server_lock_path(base: str) -> Path:
    return LOCAL_DIR / f"llm-{hashlib.sha1(_norm(base).encode()).hexdigest()[:10]}.lock"


def effective_workers(default: int = 2) -> int:
    """Il llama-server del fisso ha 1 slot: con provider locale un solo thread di studio alla volta."""
    try:
        first = provider_order()[:1]
        if first == ["modal"]:
            return int(settings.extra.get("modal_workers") or MODAL_WORKERS_DEFAULT)
        return 1 if first == ["local"] else default
    except Exception:
        return default


def _post_chat(base: str, payload: dict, has_images: bool = False) -> dict:
    """Una sola richiesta alla volta per server (anche tra processi): il llama-server ha 1 slot."""
    timeout = local_timeout_s()
    try:
        with file_lock(_server_lock_path(base), f"studyhub pid {os.getpid()}", timeout=3 * timeout, poll_s=0.5):
            return _post_chat_locked(base, payload, has_images, timeout)
    except LockTimeout as e:
        raise ClaudeError(f"Local LLM error: server locale occupato ({e})")


def _post_chat_locked(base: str, payload: dict, has_images: bool, timeout: float) -> dict:
    req = _local_request(base, "/v1/chat/completions", data=json.dumps(payload).encode("utf-8"),
                         headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        corpo = ""
        if has_images:
            try:
                corpo = e.read().decode("utf-8", "replace")[:600]
            except Exception:
                pass
            if re.search(r"image|mmproj|multimodal|vision", corpo, re.I):
                _vision[base] = (_now(), False)   # llama.cpp senza mmproj: da ora non si riprova
                raise NoVision(f"{base} non legge le immagini")
        # 5xx e chiave/percorso rifiutati: è la macchina; altri 4xx (richiesta sbagliata) falliscono ovunque.
        if e.code in (401, 403):
            _auth_failed.add(base)
        if e.code >= 500 or e.code in (401, 403, 404):
            raise _HostDown(f"{base}: HTTP {e.code}")
        if e.code == 400:
            raise _BadRequest(f"Local LLM error: HTTP 400 da {base}")
        raise ClaudeError(f"Local LLM error: HTTP {e.code} da {base}")
    except TimeoutError:
        # Il server è vivo ma lento (o la generazione è lunga): non si ricomincia da capo su un'altra macchina.
        invalidate_local_llm(base)
        raise ClaudeError(f"Local LLM error: nessuna risposta da {base} entro {timeout:g}s")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise _HostDown(f"{base}: {e}")


# LaTeX scritto con un solo backslash dentro una stringa JSON: `\triangle`, `\rightarrow`, `\frac`, `\beta`
# diventerebbero TAB, CR, form feed e backspace; `\sum`, `\cdot`, `\alpha` sono escape non validi.
# `\n` resta un a capo, tranne i comandi LaTeX che iniziano per n (elenco chiuso: `\nella` è un a capo).
_LATEX_N = r"(?:abla|eq|eg|u|ot|exists|leq|geq|mid|parallel|subseteq|subset|ewline|orm|atural|ewcommand|ewpage)(?![A-Za-z])"
_JSON_ESCAPE = re.compile(r'\\(\\|[bfrt](?=[A-Za-z])|n(?=' + _LATEX_N + r')|u(?![0-9a-fA-F]{4})|[^"\\/bfnrtu])')


def fix_latex_escapes(text_json: str) -> str:
    """Raddoppia i backslash del LaTeX nel testo JSON grezzo, prima di json.loads. Le coppie `\\\\` restano."""
    return _JSON_ESCAPE.sub(lambda m: m.group(0) if m.group(1) == "\\" else "\\\\" + m.group(1), text_json)


def _extract_json(raw: str):
    """JSON dalla risposta del modello: toglie i blocchi <think>, prende il primo {...} e ripara se serve."""
    raw = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL)
    raw = re.sub(r"^.*?</think>", "", raw, flags=re.DOTALL)  # <think> aperto dal template, chiuso nella risposta
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    text_json = fix_latex_escapes(match.group(0) if match else raw)
    try:
        data = json.loads(text_json, strict=False)
    except Exception:
        try:
            import json_repair
            data = json_repair.loads(text_json)
        except Exception as e:
            raise ClaudeError(f"Local LLM JSON parse error: {e}")
    # json_repair restituisce "" o una stringa per un testo senza JSON: non è una risposta valida, e chi
    # chiama indicizza data["..."]. Meglio un ClaudeError, che fa passare al provider successivo.
    if not isinstance(data, dict):
        raise ClaudeError("Local LLM JSON parse error: la risposta non contiene un oggetto JSON")
    return data


def _get_json(base: str, path: str, timeout: float = HEALTH_TIMEOUT_S * 3):
    try:
        req = _local_request(base, path)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def _model_entry(models, wanted: str) -> dict | None:
    data = models.get("data") if isinstance(models, dict) else None
    if not isinstance(data, list) or not data:
        return None
    entries = [m for m in data if isinstance(m, dict)]
    return next((m for m in entries if m.get("id") == wanted or wanted in (m.get("aliases") or [])),
                entries[0] if entries else None)


def server_model(base: str) -> str | None:
    """Identificativo annunciato dal server, con cache per indirizzo e alias richiesto."""
    wanted = get_local_llm_model()
    key = base, wanted
    with _cache_lock:
        hit = _server_models.get(key)
    if hit and _now() - hit[0] < (CACHE_OK_S if hit[1] else CACHE_NONE_S):
        return hit[1]
    entry = _model_entry(_get_json(base, "/v1/models", HEALTH_TIMEOUT_S), wanted) or {}
    model = entry.get("id")
    if not model or model == LOCAL_MODEL:
        props = _get_json(base, "/props", HEALTH_TIMEOUT_S)
        if isinstance(props, dict):
            path = props.get("model_path")
            if isinstance(path, str):
                path = path.replace("\\", "/").rsplit("/", 1)[-1]
            model = props.get("model") or path or model
    model = model.strip() if isinstance(model, str) else None
    with _cache_lock:
        _server_models[key] = (_now(), model or None)
    return model or None


def _vision_from_models(models, wanted: str) -> bool | None:
    """Router llama.cpp: /v1/models elenca per ogni modello gli argomenti di avvio; --mmproj = ha la vista."""
    entry = _model_entry(models, wanted)
    if not entry:
        return None
    caps = entry.get("capabilities")
    if isinstance(caps, list) and any(str(c).lower() in ("vision", "multimodal", "image") for c in caps):
        return True
    args = (entry.get("status") or {}).get("args")
    if isinstance(args, list):
        return "--mmproj" in args
    return None


def server_vision(base: str) -> bool | None:
    """True/False se il server dichiara di leggere (o no) le immagini, None se non si capisce (si prova e si ripiega).
    llama-server singolo: /props -> modalities.vision. Router: /v1/models -> argomenti di avvio (--mmproj)."""
    hit = _vision.get(base)
    if hit and _now() - hit[0] < CACHE_OK_S:
        return hit[1]
    props = _get_json(base, "/props")
    mod = props.get("modalities") if isinstance(props, dict) else None
    if isinstance(mod, dict) and "vision" in mod:
        verdict: bool | None = bool(mod["vision"])
    else:
        verdict = _vision_from_models(_get_json(base, "/v1/models"), get_local_llm_model())
    _vision[base] = (_now(), verdict)
    return verdict


def local_llm_healthy(exclude: tuple | list = ()) -> list[str]:
    """Tutti i server sani, in ordine di priorità (controlli in parallelo)."""
    skip = {_norm(u) for u in exclude}
    cands = [c for c in local_llm_candidates() if c not in skip]
    if not cands:
        return []
    pool = ThreadPoolExecutor(max_workers=len(cands), thread_name_prefix="llm-health")
    try:
        futures = [pool.submit(_probe, c) for c in cands]
        return [c for c, f in zip(cands, futures) if f.result()]
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def _openai_blocks(blocks: list[dict]) -> list[dict]:
    out = []
    for b in blocks:
        if b.get("type") == "image":
            out.append({"type": "image_url", "image_url": {"url": f"data:{b['media_type']};base64,{b['data']}"}})
        else:
            out.append({"type": "text", "text": b["text"]})
    return out


def _validated_vision_content(content: list[dict]) -> list[dict]:
    try:
        from .vision import validate_image_block
    except ImportError:
        raise ValueError("Pillow è necessario per validare le immagini.") from None
    return [validate_image_block(b) if b.get("type") == "image" else b for b in content]


def _local_vision(system: str, content: list[dict], schema: dict, *, validated: bool = False) -> tuple[dict, str]:
    """Come _local, ma con foto: solo su un server che le legge. Ritorna (risposta grezza, server)."""
    if not validated:
        content = _validated_vision_content(content)
    intro = (f"{system}\n\nNON inserire tag <think> o ragionamenti preliminari. "
             f"Rispondi ESCLUSIVAMENTE con un oggetto JSON valido conforme a questo schema:\n"
             f"{json.dumps(schema, ensure_ascii=False)}")
    payload = {
        "model": get_local_llm_model(),
        "messages": [{"role": "user", "content": _openai_blocks([{"type": "text", "text": intro}, *content])}],
        "temperature": 0.2,
        "max_tokens": 5120,
    }
    errors = []
    for base in local_llm_healthy():
        if server_vision(base) is False:
            errors.append(f"{base}: senza vista")
            continue
        try:
            return _post_json(base, payload, schema, has_images=True), base
        except NoVision as e:
            errors.append(str(e))
        except _HostDown as e:
            invalidate_local_llm(base)
            errors.append(str(e))
    raise NoVision("nessun server locale con vista (" + "; ".join(errors or ["nessun server raggiungibile"]) + ")")


def _local(system: str, text: str, schema: dict, quality: str, content: list[dict] | None = None,
           *, validated: bool = False) -> LLMResult:
    t0 = time.time()
    if content and any(b.get("type") == "image" for b in content):
        res, _base = _local_vision(system, content, schema, validated=validated)
        msg = (res.get("choices") or [{}])[0].get("message", {})
        raw = msg.get("content") or msg.get("reasoning_content") or ""
        return LLMResult(_extract_json(raw), "local", res.get("model") or get_local_llm_model(),
                         round(time.time() - t0, 1), images_sent=sum(1 for b in content if b.get("type") == "image"),
                         usage=res.get("usage"))
    prompt = (
        f"{system}\n\nNON inserire tag <think> o ragionamenti preliminari. "
        f"Rispondi ESCLUSIVAMENTE con un oggetto JSON valido conforme a questo schema:\n"
        f"{json.dumps(schema, ensure_ascii=False)}\n\nTesto di partenza:\n{text}"
    )
    payload = {
        "model": get_local_llm_model(),
        "messages": [
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.2,
        "max_tokens": 5120,
    }
    tried: list[str] = []
    errors: list[str] = []
    res = None
    for _ in range(MAX_LOCAL_ATTEMPTS):
        base = get_local_llm_url(exclude=tried)
        if base is None:
            if tried:
                break
            base = FALLBACK_LOCAL_URL  # nessun controllo di salute ha risposto: ultimo tentativo alla cieca
        try:
            res = _post_json(base, payload, schema)
            break
        except _HostDown as e:
            errors.append(str(e))
            invalidate_local_llm(base)  # il prossimo giro sceglie un'altra macchina (o ricontrolla tutte)
            tried.append(base)
    if res is None:
        raise ClaudeError("Local LLM error: " + " · ".join(errors or ["nessun server raggiungibile"]))

    msg = (res.get("choices") or [{}])[0].get("message", {})
    raw = msg.get("content") or ""
    if not raw.strip() and msg.get("reasoning_content"):
        raw = msg.get("reasoning_content")
    data = _extract_json(raw)
    model_name = res.get("model") or get_local_llm_model()
    return LLMResult(data, "local", model_name, round(time.time() - t0, 1), usage=res.get("usage"))


def _gemini(system: str, text: str, schema: dict, quality: str, kind: str | None = None, private: bool = False) -> LLMResult:
    # Privacy check before calling external provider
    decision = check_external_allowed("gemini", text, kind=kind, private=private)
    log_provider_selection("gemini", decision, text)
    if not decision.allowed:
        raise ClaudeError(f"Privacy filter blocked Gemini: {decision.reason}")

    exe = _agy_exe()
    if not exe:
        raise ClaudeError("Antigravity (agy) non trovato.")
    from . import health

    try:
        result = _gemini_request(exe, system, text, schema, quality)
    except (ClaudeError, OSError) as e:
        health.record("gemini", health.classify(str(e), limited=isinstance(e, RateLimited)))
        raise
    health.record("gemini", "available")
    return result


def _gemini_request(exe: str, system: str, text: str, schema: dict, quality: str) -> LLMResult:
    AGY_CWD.mkdir(parents=True, exist_ok=True)
    model = GEMINI_MODELS[quality]
    prompt = (f"{system}\n\nNON usare strumenti, file, terminale o web: rispondi direttamente con il JSON "
              f"richiesto, basandoti solo sul testo qui sotto.\n\n{text}")
    msg = json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}, ensure_ascii=False)
    cmd = [exe, "--input-format", "stream-json", "--output-format", "stream-json", "--model", model,
           "--sandbox", "--disable-slash-commands", "--json-schema", json.dumps(schema, ensure_ascii=False), "-p="]
    t0 = time.time()
    try:
        proc = subprocess.run(cmd, input=msg + "\n", capture_output=True, text=True, encoding="utf-8",
                              errors="replace", cwd=AGY_CWD, timeout=AGY_TIMEOUT_S,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise ClaudeError("Gemini non ha risposto entro il tempo massimo.")
    result = None
    for line in proc.stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("event") == "result":
            result = ev.get("result") or {}
    if not result or result.get("status") != "SUCCESS":
        err = str((result or {}).get("error") or proc.stderr[-500:] or "nessuna risposta")
        if "quota" in err.lower() or "limit" in err.lower():
            raise RateLimited(f"Gemini: {err[:300]}")
        raise ClaudeError(f"Gemini: {err[:500]}")
    data = result.get("structured_output")
    if not isinstance(data, dict):
        raise ClaudeError("Gemini non ha restituito un JSON valido.")
    return LLMResult(data, "gemini", model, round(time.time() - t0, 1))


def _modal_key() -> str:
    k = os.environ.get("STUDYHUB_MODAL_KEY")
    if k:
        return k.strip()
    f = LOCAL_DIR / "secrets" / "modal_llm_key"
    try:
        return f.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def modal_url() -> str | None:
    url = os.environ.get("STUDYHUB_MODAL_URL") or settings.extra.get("modal_llm_url")
    return url.rstrip("/") if url else None


def modal_model() -> str:
    return os.environ.get("STUDYHUB_MODAL_MODEL") or settings.extra.get("modal_llm_model") or MODAL_MODEL_DEFAULT


def modal_configured() -> bool:
    return bool(modal_url() and _modal_key())


def _providers_for(decision, text: str, kind: str | None, private: bool) -> list[str]:
    """Provider ammessi. Bloccati gli esterni: restano il locale e, se il motivo era solo l'OCR, Modal."""
    order = provider_order()
    if decision.allowed and kind in CLAUDE_SUBSCRIPTION_KINDS:
        # Ammesso solo per Claude (abbonamento): prima Sonnet, il 35B di riserva; mai Gemini o Modal.
        pref = (settings.extra.get("ai_provider") or "auto").lower()
        return ["claude", "local"] if pref in ("auto", "claude") else ["local"]
    if decision.allowed:
        return order
    allowed = ["local"]
    if "modal" in order and check_external_allowed("modal", text, kind=kind, private=private).allowed:
        allowed.append("modal")
    kept = [p for p in order if p in allowed]
    return kept or ["local"]


class _Redirect303(urllib.request.HTTPRedirectHandler):
    max_redirections = 40     # Modal risponde 303 ogni 150 s finché la generazione non finisce


_modal_opener = urllib.request.build_opener(_Redirect303)


def _modal_post(payload: dict) -> dict:
    req = urllib.request.Request(f"{modal_url()}/v1/chat/completions", data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {_modal_key()}"})
    try:
        with _modal_opener.open(req, timeout=MODAL_TIMEOUT_S) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ClaudeError(f"Modal: HTTP {e.code}")
    except (urllib.error.URLError, OSError, json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ClaudeError(f"Modal: {e}")


def _modal(system: str, text: str, schema: dict, quality: str) -> LLMResult:
    """Server vLLM su Modal: stesso prompt del locale, schema JSON vincolato, una ripresa se troncata."""
    t0 = time.time()
    model = modal_model()
    prompt = (
        f"{system}\n\nNON inserire tag <think> o ragionamenti preliminari. "
        f"Rispondi ESCLUSIVAMENTE con un oggetto JSON valido conforme a questo schema:\n"
        f"{json.dumps(schema, ensure_ascii=False)}\n\nTesto di partenza:\n{text}"
    )
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2,
               "max_tokens": 10240,
               "response_format": {"type": "json_schema",
                                   "json_schema": {"name": "risposta", "schema": schema, "strict": True}}}
    if model.startswith("qwen"):
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        payload["reasoning_effort"] = "low" if quality == "veloce" else "medium"
    res = _modal_post(payload)
    if _finish_reason(res) == "length":
        payload["max_tokens"] = MAX_TOKENS_CAP
        res = _modal_post(payload)
        if _finish_reason(res) == "length":
            raise ClaudeError("Modal: risposta troncata anche con il tetto di token")
    msg = (res.get("choices") or [{}])[0].get("message", {})
    data = _extract_json(msg.get("content") or "")
    return LLMResult(data, "modal", res.get("model") or model, round(time.time() - t0, 1), usage=res.get("usage"))


def run_json(system: str, text: str | Prompt, schema: dict, quality: str = "accurato",
             kind: str | None = None, private: bool = False) -> LLMResult:
    """Chiamata con output JSON (schema). quality: veloce (correzioni) | accurato (generazione).

    Args:
        kind: Tipo di job per privacy (es. "exam_answers", "transcript", "personal_notes")
        private: Forza modalità privata (solo provider locali)
    """
    ocr = False
    if isinstance(text, Prompt):
        ocr = text.ocr_source
        text = text.text
    decision = check_external_allowed("claude", text, kind=kind, private=private or ocr)
    providers = _providers_for(decision, text, kind, private)
    if settings.extra.get("modal_only") and "modal" not in providers:
        # turbo: le unità che la privacy tiene a casa non vanno in fila al 35B, restano per il turno locale
        raise ClaudeError(SOLO_LOCALE + (decision.reason or "privacy"))
    errors = [] if decision.allowed else [decision.reason]
    if not decision.allowed:
        log_provider_selection("claude", decision)
    for prov in providers:
        try:
            if prov == "local":
                return _local(system, text, schema, quality)
            if prov == "modal":
                return _modal(system, text, schema, quality)
            if prov == "gemini":
                return _gemini(system, text, schema, quality, kind=kind, private=private)
            log_provider_selection("claude", decision, text)
            res = claude_run(system, [{"type": "text", "text": text}], schema, model=CLAUDE_MODELS[quality])
            return LLMResult(res.data, "claude", res.model, res.duration_s)
        except (ClaudeError, RateLimited, OSError) as e:
            errors.append(f"{prov}: {e}")
    raise ClaudeError(" · ".join(errors))


def run_json_content(system: str, content: list[dict], schema: dict, quality: str = "accurato",
                     kind: str | None = None, private: bool = False, *, require_images: bool = False) -> LLMResult:
    """Come run_json ma con contenuto misto: blocchi {"type": "text", "text"} e {"type": "image", "media_type", "data"}.

    Le foto vanno solo a un modello con vista: server locale che le legge (rilevato da /props o /v1/models, altrimenti
    si prova e si ripiega), Claude o Codex. Se nessuno può, la chiamata si rifà con il solo
    testo e `images_sent` resta 0: chi chiama DEVE dirlo all'utente, le foto non sono state lette.
    Con `require_images` l'ultimo errore di visione risale al chiamante senza ripiegare sul testo."""
    has_images = any(b.get("type") == "image" for b in content)
    prompt = Prompt.from_blocks(content)
    text = prompt.text
    private = private or prompt.ocr_source or any(b.get("ocr_source") for b in content)
    if not has_images:
        if require_images:
            raise NoVision("Nessuna immagine da leggere.")
        return run_json(system, prompt, schema, quality, kind=kind, private=private)
    content = [{k: v for k, v in block.items() if k != "ocr_source"} for block in content]
    content = _validated_vision_content(content)
    images = [b for b in content if b.get("type") == "image"]
    decision = check_external_allowed("claude", text, kind=kind, private=private)
    providers = [p for p in _providers_for(decision, text, kind, private) if p in ("local", "claude")] \
        if decision.allowed and not private else ["local"]
    if not decision.allowed:
        log_provider_selection("claude", decision)
    vision_error = None
    for prov in providers:
        try:
            if prov == "local":
                return _local(system, text, schema, quality, content=content, validated=True)
            if prov == "claude":
                log_provider_selection("claude", decision, text)
                blocks = [{"type": "image", "source": {"type": "base64", "media_type": b["media_type"], "data": b["data"]}}
                          if b.get("type") == "image" else b for b in content]
                res = claude_run(system, blocks, schema, model=CLAUDE_MODELS[quality])
                return LLMResult(res.data, "claude", res.model, res.duration_s, images_sent=len(images))
        except (ClaudeError, OSError) as e:
            vision_error = e  # NoVision, host caduto, quota: si prova il successivo
    if not private and decision.allowed and "claude" in providers:
        codex_decision = check_external_allowed("codex", text, kind=kind, private=private)
        if (codex_decision.allowed and codex_decision.sensitivity in ("none", "low")
                and codex_runner.available()):
            try:
                res = codex_runner.run(system, text, schema, effort="low" if quality == "veloce" else "medium",
                                       images=images)
                return LLMResult(res.data, "codex", res.model, res.duration_s, images_sent=len(images))
            except codex_runner.CodexError as e:
                vision_error = e
            except OSError as e:
                vision_error = codex_runner.CodexError(str(e))
    if require_images or providers == ["local"]:
        if not decision.allowed and isinstance(vision_error, NoVision):
            raise VisionBlockedByPrivacy(decision.reason) from vision_error
        raise vision_error or NoVision("Nessun provider con vista disponibile.")
    res = run_json(system, text, schema, quality, kind=kind, private=private)
    res.images_sent = 0
    return res
