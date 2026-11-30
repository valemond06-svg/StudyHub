"""Panopto UniVR: elenco registrazioni dal blocco Moodle, login SSO, info sui flussi.

Il login Panopto passa da Moodle (provider "MoodleDidattica"): lo facciamo fare a Chromium
headless con i cookie Moodle già salvati, poi riusiamo i cookie Panopto con httpx.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import quote
from uuid import UUID

import httpx
from playwright.sync_api import sync_playwright

from ..config import settings, _keyring_get, _keyring_set
from ..sync.auth import MoodleSession

PANOPTO = "https://univr.cloud.panopto.eu"
INSTANCE = "MoodleDidattica"
COOKIE_FILE = settings.secrets_dir / "panopto.json"
KEYRING_SERVICE = "studyhub"
KEYRING_PANOPTO_COOKIES = "panopto_cookies"
_LINK_RE = re.compile(r"<a href='(https://[^']*Viewer\.aspx\?id=([0-9a-f-]{36})[^']*)'[^>]*>([^<]+)</a>")


class PanoptoAuthError(Exception):
    pass


@dataclass
class PanoptoSession:
    id: str
    title: str
    viewer_url: str


@dataclass
class Stream:
    tag: str            # DV (camera), SCREEN, OBJECT…
    name: str
    url: str            # HLS m3u8
    start: float        # secondi rispetto all'inizio della sessione
    end: float


def list_course_sessions(sess: MoodleSession, course_id: int) -> list[PanoptoSession]:
    with sess.http() as c:
        r = c.post("/blocks/panopto/panopto_content.php", data={"sesskey": sess.sesskey, "courseid": course_id})
        r.raise_for_status()
    seen, out = set(), []
    for url, sid, title in _LINK_RE.findall(r.text):
        if sid not in seen:
            seen.add(sid)
            out.append(PanoptoSession(sid, unescape(title).strip(), unescape(url)))
    return out


def _login_url(viewer_url: str) -> str:
    """Pagina di login di Panopto con il provider Moodle, che poi torna alla registrazione.

    Fino a novembre 2026 bastava il POST del blocco Moodle (`instance=MoodleDidattica`) verso il Viewer. Dal 29/11
    Panopto apre il Viewer in modo anonimo (pulsante «Accedi») senza mandare all'SSO: niente `.ASPXAUTH`. Passando da
    Login.aspx?instance=… il giro SSO via Moodle parte e finisce sul Viewer con la sessione."""
    path = viewer_url.replace(PANOPTO, "", 1) if viewer_url.startswith(PANOPTO) else viewer_url
    return f"{PANOPTO}/Panopto/Pages/Auth/Login.aspx?instance={INSTANCE}&ReturnUrl={quote(path, safe='')}"


def _login_with_browser(sess: MoodleSession, viewer_url: str) -> dict[str, str]:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(locale="it-IT")
        ctx.add_cookies([{"name": k, "value": v, "domain": "moodledidattica.univr.it", "path": "/",
                          "secure": True} for k, v in sess.cookies.items()])
        page = ctx.new_page()
        page.goto(_login_url(viewer_url))
        try:
            page.wait_for_url(re.compile(r".*/Panopto/Pages/Viewer\.aspx.*"), timeout=45000)
        except Exception:
            pass
        cookies = {c["name"]: c["value"] for c in ctx.cookies(PANOPTO)}
        browser.close()
    if ".ASPXAUTH" not in cookies:
        raise PanoptoAuthError("Login Panopto non riuscito (sessione Moodle scaduta? esegui `studyhub login`).")
    return cookies


def _viewer_url_qualsiasi(ctx, sesskey: str, course_ids: list[int]) -> str | None:
    """Il primo link a una registrazione Panopto nei corsi indicati (serve solo come porta d'ingresso SSO)."""
    for cid in course_ids:
        try:
            r = ctx.request.post(f"{settings.moodle_url}/blocks/panopto/panopto_content.php",
                                 form={"sesskey": sesskey, "courseid": str(cid)})
        except Exception:  # noqa: BLE001
            continue
        if r.ok:
            m = _LINK_RE.search(r.text())
            if m:
                return unescape(m.group(1))
    return None


def login_nel_profilo(ctx, page, sesskey: str, course_ids: list[int], attesa_s: int = 120) -> bool:
    """Login Panopto dentro il profilo Chromium già loggato a Moodle (`studyhub login`).

    Fa lo stesso POST del blocco Moodle verso una registrazione qualsiasi, aspetta il Viewer
    (la finestra è visibile: se Panopto chiede qualcosa si risponde lì) e salva i cookie come
    `_relogin`. True se il cookie .ASPXAUTH è stato salvato."""
    viewer_url = _viewer_url_qualsiasi(ctx, sesskey, course_ids)
    if not viewer_url:
        return False
    page.goto(_login_url(viewer_url))
    try:
        page.wait_for_url(re.compile(r".*/Panopto/Pages/Viewer\.aspx.*"), timeout=attesa_s * 1000)
    except Exception:  # noqa: BLE001 - si guarda comunque se il cookie c'è
        pass
    cookies = {c["name"]: c["value"] for c in ctx.cookies(PANOPTO)}
    if ".ASPXAUTH" not in cookies:
        return False
    # Salva in keyring (primary) e file (fallback/compatibilità)
    cookies_json = json.dumps(cookies)
    if not _keyring_set(KEYRING_SERVICE, KEYRING_PANOPTO_COOKIES, cookies_json):
        COOKIE_FILE.write_text(cookies_json, encoding="utf-8")
    return True


_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
_ITALIA = timezone(timedelta(hours=1))  # niente tzdata su Windows; le lezioni sono di giorno, la data non cambia


def session_date(info: dict) -> str | None:
    """Data (YYYY-MM-DD, ora italiana) della registrazione da DeliveryInfo: `SessionStartTime` è in secondi dal
    1601-01-01 UTC (epoca FILETIME di Windows, es. 13440153050 = novembre 2026)."""
    try:
        secs = float((info.get("Delivery") or {}).get("SessionStartTime"))
    except (TypeError, ValueError):
        return None
    if not 12_000_000_000 < secs < 14_500_000_000:  # 1981-2060: fuori da qui il dato non è affidabile
        return None
    return (_FILETIME_EPOCH + timedelta(seconds=secs)).astimezone(_ITALIA).date().isoformat()


class Panopto:
    def __init__(self, sess: MoodleSession):
        self.sess = sess
        # Carica cookie da keyring prima, poi file
        cookies_data = _keyring_get(KEYRING_SERVICE, KEYRING_PANOPTO_COOKIES)
        cookies = {}
        if cookies_data:
            try:
                cookies = json.loads(cookies_data)
            except Exception:
                pass
        if not cookies and COOKIE_FILE.exists():
            try:
                cookies = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
            except Exception:
                pass
        self.http = httpx.Client(base_url=PANOPTO, cookies=cookies, follow_redirects=True,
                                 timeout=httpx.Timeout(30, read=120))

    def close(self) -> None:
        self.http.close()

    def _relogin(self, viewer_url: str) -> None:
        cookies = _login_with_browser(self.sess, viewer_url)
        cookies_json = json.dumps(cookies)
        if not _keyring_set(KEYRING_SERVICE, KEYRING_PANOPTO_COOKIES, cookies_json):
            COOKIE_FILE.write_text(cookies_json, encoding="utf-8")
        self.http.cookies.clear()
        for k, v in cookies.items():
            self.http.cookies.set(k, v, domain="univr.cloud.panopto.eu")

    def delivery_info(self, s: PanoptoSession) -> dict:
        for attempt in range(2):
            r = self._delivery_request(s.id, refresh=True)
            data = r.json()
            if "Delivery" in data:
                return data
            if data.get("LoginRedirect") and attempt == 0:
                self._relogin(s.viewer_url)
                continue
            raise PanoptoAuthError(data.get("ErrorMessage", "DeliveryInfo fallita"))
        raise PanoptoAuthError("DeliveryInfo fallita")

    def _delivery_request(self, delivery_id: str, refresh: bool, **options) -> httpx.Response:
        return self.http.post("/Panopto/Pages/Viewer/DeliveryInfo.aspx", data={
            "deliveryId": delivery_id, "responseType": "json", "isEmbed": "false",
            "refreshAuthCookie": "true" if refresh else "false",
        }, **options)

    @staticmethod
    def streams(info: dict) -> list[Stream]:
        out = []
        for st in info["Delivery"].get("Streams", []):
            if st.get("StreamUrl"):
                out.append(Stream(st.get("Tag") or "", st.get("Name") or "", st["StreamUrl"],
                                  float(st.get("RelativeStart") or 0), float(st.get("RelativeEnd") or 0)))
        return out

    def cookie_header(self) -> str:
        return "; ".join(f"{c.name}={c.value}" for c in self.http.cookies.jar)

    def captions(self, s: PanoptoSession, languages: list[int] | None = None) -> str | None:
        """SRT dei sottotitoli Panopto, se esistono (altrimenti None). 21 = italiano su UniVR."""
        for lang in languages or [21, 0]:
            r = self.http.get("/Panopto/Pages/Transcription/GenerateSRT.ashx",
                              params={"id": s.id, "language": str(lang)})
            if r.status_code == 200 and "-->" in r.text:
                return r.text
        return None


def login_status(delivery_id: str | None) -> str:
    """Verifica i cookie salvati su una registrazione nota, senza rinnovarli."""
    client = None
    try:
        client = Panopto(MoodleSession({}, ""))
        if not client.http.cookies.get(".ASPXAUTH"):
            return "missing"
        if not delivery_id:
            return "unverified"
        response = client._delivery_request(str(UUID(delivery_id)), refresh=False, timeout=3, follow_redirects=False)
        if response.is_redirect or response.status_code in (401, 403):
            return "expired"
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            if data.get("LoginRedirect"):
                return "expired"
            if data.get("Delivery"):
                return "authenticated"
        return "unverified"
    except (httpx.HTTPError, OSError, ValueError, TypeError):
        return "unreachable"
    finally:
        if client is not None:
            client.close()
