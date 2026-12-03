import base64
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pymupdf
import pytest
from conftest import inserisci_corso
from fastapi.testclient import TestClient
from PIL import Image

from studyhub.ai import codex_runner, guided, lecture_notes, llm, vision
from studyhub.api import app as api, phone_bridge
from studyhub.study import session as study_session
from test_sessione_foto import _idx, _modello, _png, senza_lezioni_in_background, sid  # noqa: F401

AUTH = {"Authorization": "Bearer test-api-token-12345"}
LAN = "192.168.1.20"
TAILSCALE = "100.64.1.2"


def _data_pdf(raw):
    return "data:application/pdf;base64," + base64.b64encode(raw).decode("ascii")


@pytest.fixture
def pdf():
    with pymupdf.open() as doc:
        for n in range(3):
            page = doc.new_page(width=320 + n * 40, height=240)
            page.insert_text((30, 60), f"Pagina {n + 1}")
        return _data_pdf(doc.tobytes())


@pytest.fixture
def ui(ambiente, monkeypatch):
    dist = ambiente / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<p>StudyHub</p>", encoding="utf-8")
    monkeypatch.setenv("STUDYHUB_UI_DIST", str(dist))


@pytest.fixture
def bridge(ambiente, monkeypatch):
    monkeypatch.setenv("STUDYHUB_ALLOW_LAN", "1")
    monkeypatch.setattr(phone_bridge, "_captures", {})
    monkeypatch.setattr(phone_bridge, "_logins", {})
    monkeypatch.setattr(phone_bridge, "_mobile_tokens", {})
    monkeypatch.setattr(phone_bridge, "detect_reachable_hosts", lambda port, host: [
        {"kind": "tailscale", "label": "Tailscale", "url": f"http://{TAILSCALE}:{port}"},
        {"kind": "lan", "label": "Wi-Fi locale", "url": f"http://{LAN}:{port}"},
    ])
    with_clients = SimpleNamespace(
        pc=TestClient(api.app, base_url="http://127.0.0.1:8766", client=("127.0.0.1", 50000), headers=AUTH),
        phone=TestClient(api.app, base_url=f"http://{LAN}:8766", client=(LAN, 50001)),
    )
    yield with_clients
    with_clients.pc.close()
    with_clients.phone.close()


def _open_jpeg(url):
    assert url.startswith(vision.JPEG_DATA_HEADER)
    return Image.open(io.BytesIO(base64.b64decode(url.removeprefix(vision.JPEG_DATA_HEADER))))


def test_render_pdf_and_prepare_images(pdf):
    result = vision.render_pdf_data_url(pdf, max_pages=2, max_side=500)
    assert result["total_pages"] == 3 and result["truncated"]
    assert len(result["pages"]) == 2
    for data_url in result["pages"]:
        with _open_jpeg(data_url) as image:
            assert image.format == "JPEG" and max(image.size) == 500
    assert vision.check_data_urls([pdf]) == [pdf]
    ready, skipped = vision.prepare_images([_png(), pdf, "invalido"], limit=3)
    assert len(ready) == 3 and skipped == 2
    assert all(block["media_type"] == "image/jpeg" for block in ready)
    assert vision.prepare_images([_data_pdf(b"%PDF-corrotto")]) == ([], 1)


def test_pdf_cifrato_e_non_valido():
    with pymupdf.open() as doc:
        doc.new_page()
        encrypted = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="utente")
    for value in (None, "data:application/pdf;base64,", "data:application/pdf;base64,%", _data_pdf(b"non pdf"),
                  _data_pdf(encrypted)):
        with pytest.raises(ValueError):
            vision.render_pdf_data_url(value)


def test_pdf_endpoint_auth_csrf_e_limiti(ambiente, monkeypatch, pdf, ui):
    browser = TestClient(api.app)
    url = "/api/vision/pdf-pages"
    body = {"data_url": pdf, "max_pages": 2}
    assert browser.post(url, json=body).status_code in (401, 403)
    browser.get("/")
    assert browser.post(url, json=body).status_code == 403
    response = browser.post(url, json=body, headers={"X-CSRF-Token": browser.cookies["csrf_token"]})
    assert response.status_code == 200
    assert response.json() == vision.render_pdf_data_url(pdf, max_pages=2)
    assert browser.post(url, json={"data_url": _data_pdf(b"no")}, headers=AUTH).status_code == 400
    assert browser.post(url, json={**body, "max_pages": 7}, headers=AUTH).status_code == 422
    monkeypatch.setattr(vision, "MAX_DECODED_BYTES", 10)
    assert browser.post(url, json=body, headers=AUTH).status_code == 413


def test_answer_photo_con_pdf(pdf, sid, monkeypatch):
    model = _modello(monkeypatch, images_sent=3)
    result = study_session.answer_photo(sid, _idx(sid, "esercizio"), {"images": [pdf]})
    assert result["score"] == 0.9 and result["graded_by"] == "ai"
    assert [block["type"] for block in model.content] == ["text", "image", "image", "image", "text"]


def test_studio_conta_le_pagine_pdf_escluse(sid, monkeypatch):
    with pymupdf.open() as doc:
        for _ in range(vision.MAX_IMAGES + 2):
            doc.new_page(width=320, height=240)
        data_url = _data_pdf(doc.tobytes())
    model = _modello(monkeypatch, images_sent=vision.MAX_IMAGES)

    result = study_session.answer_photo(sid, _idx(sid, "esercizio"), {"images": [data_url]})

    assert sum(block["type"] == "image" for block in model.content) == vision.MAX_IMAGES
    assert "Escluse 2 pagine o foto" in result["feedback_md"]


def test_worker_appunti_usa_il_lock_della_vision(ambiente, db, monkeypatch, pdf):
    inserisci_corso(db)
    root = ambiente / "uni"
    folder = root / "corso1" / "lezione1"
    folder.mkdir(parents=True)
    (folder / "transcript.json").write_text(json.dumps({"segments": []}), encoding="utf-8")
    path = root / "corso1" / "lezione_1.pdf"
    path.write_bytes(base64.b64decode(pdf.partition(",")[2]))
    db.execute("INSERT INTO lectures (id, course_id, title, folder, number) VALUES (1, 1, 'Lezione', ?, 1)",
               (folder.relative_to(root).as_posix(),))
    db.execute("INSERT INTO documents (id, course_id, path, kind, sha256) VALUES (1, 1, ?, 'pdf', 'test-pdf')",
               (path.relative_to(root).as_posix(),))
    db.execute("INSERT INTO pages (doc_id, page, is_scan) VALUES (1, 1, 1), (1, 2, 0)")
    db.commit()
    monkeypatch.setattr("studyhub.ingest.extract.PAGE_CACHE", ambiente / "page-cache")
    open_pdf = pymupdf.open

    def open_with_lock(*args, **kwargs):
        assert vision.PDF_LOCK._is_owned()
        return open_pdf(*args, **kwargs)

    monkeypatch.setattr(pymupdf, "open", open_with_lock)
    _, blocks, _, _ = lecture_notes.build_input(1)

    assert sum(block["type"] == "image" for block in blocks) == 1
    assert any("Pagina 2" in block.get("text", "") for block in blocks)


def test_codex_cli_allega_immagini_e_pulisce_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(codex_runner, "WORK_DIR", tmp_path / "work")
    monkeypatch.setattr(codex_runner, "LOCK_FILE", tmp_path / "codex.lock")
    monkeypatch.setattr(codex_runner, "_exe", lambda: "codex")
    media_types = ["image/jpeg", "image/png", "image/webp", "image/gif", "image/x-unknown"]
    paths = []

    def run(cmd, **kwargs):
        assert cmd[-1] == "-"
        assert "Consegna dal test" in kwargs["input"]
        paths.extend(Path(cmd[i + 1]) for i, arg in enumerate(cmd) if arg == "-i")
        for i, (path, ext) in enumerate(zip(paths, ("jpg", "png", "webp", "gif", "jpg"), strict=True)):
            assert path.name == f"img_{i}.{ext}" and path.read_bytes() == bytes([i])
            assert path.parent.parent == codex_runner.WORK_DIR
        Path(cmd[cmd.index("-o") + 1]).write_text('{"esito":"corretto"}', encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(codex_runner.subprocess, "run", run)
    images = [{"media_type": mime, "data": base64.b64encode(bytes([i])).decode()}
              for i, mime in enumerate(media_types)]
    assert codex_runner.run("Tutor", "Consegna dal test", {}, images=images).data == {"esito": "corretto"}
    assert all(not path.exists() for path in paths)
    assert not list(codex_runner.WORK_DIR.iterdir())


def test_vision_fallback_da_local_e_claude_a_codex(monkeypatch):
    monkeypatch.setenv("STUDYHUB_PRIVACY_MODE", "strict")
    monkeypatch.setattr(llm, "provider_order", lambda: ["local", "claude"])
    order = []

    def local(*args, **kwargs):
        order.append("local")
        raise llm.NoVision("Senza vista")

    def claude(*args, **kwargs):
        order.append("claude")
        raise llm.ClaudeError("Non disponibile")

    def codex(system, text, schema, *, effort, images):
        order.append("codex")
        assert text == "Somma due numeri." and effort == "low"
        assert len(images) == 1 and images[0]["media_type"] == "image/jpeg"
        return codex_runner.CodexResult({"ok": True}, "codex:default", 1.2)

    monkeypatch.setattr(llm, "_local", local)
    monkeypatch.setattr(llm, "claude_run", claude)
    monkeypatch.setattr(codex_runner, "available", lambda: True)
    monkeypatch.setattr(codex_runner, "run", codex)
    content = [{"type": "text", "text": "Somma due numeri."},
               {"type": "image", "media_type": "image/png", "data": _png().split(",", 1)[1]}]
    result = llm.run_json_content("Tutor", content, {}, quality="veloce", require_images=True)
    assert order == ["local", "claude", "codex"]
    assert result == llm.LLMResult({"ok": True}, "codex", "codex:default", 1.2, images_sent=1)


def test_errore_codex_ripiega_sul_testo(monkeypatch):
    monkeypatch.setenv("STUDYHUB_PRIVACY_MODE", "strict")
    monkeypatch.setattr(llm, "provider_order", lambda: ["local", "claude"])
    monkeypatch.setattr(llm, "_local", Mock(side_effect=llm.NoVision("Senza vista")))
    monkeypatch.setattr(llm, "claude_run", Mock(side_effect=llm.ClaudeError("Non disponibile")))
    monkeypatch.setattr(codex_runner, "available", lambda: True)
    monkeypatch.setattr(codex_runner, "run", Mock(side_effect=codex_runner.CodexError("Quota")))
    fallback = Mock(return_value=llm.LLMResult({"ok": True}, "local", "test", 0))
    monkeypatch.setattr(llm, "run_json", fallback)
    content = [{"type": "text", "text": "Consegna"}, vision.prepare_image(_png())]
    assert llm.run_json_content("Tutor", content, {}).images_sent == 0
    codex_runner.run.assert_called_once()
    fallback.assert_called_once_with("Tutor", "Consegna", {}, "accurato", kind=None, private=False)


@pytest.mark.parametrize("require_images", [False, True])
def test_vision_con_provider_locale_propaga_errore_senza_codex(ambiente, monkeypatch, require_images):
    monkeypatch.setitem(llm.settings.extra, "ai_provider", "local")
    monkeypatch.setenv("STUDYHUB_PRIVACY_MODE", "strict")
    error = llm.NoVision("Vista locale non disponibile")
    monkeypatch.setattr(llm, "_local", Mock(side_effect=error))
    codex = Mock(return_value=True)
    monkeypatch.setattr(codex_runner, "available", codex)
    content = [{"type": "text", "text": "Somma due numeri."}, vision.prepare_image(_png())]

    with pytest.raises(llm.NoVision) as raised:
        llm.run_json_content("Tutor", content, {}, require_images=require_images)

    assert raised.value is error
    codex.assert_not_called()


@pytest.mark.parametrize(("private", "ocr"), [(True, False), (False, True)])
@pytest.mark.parametrize("with_image", [True, False])
def test_vision_privata_e_ocr_restano_sul_locale(monkeypatch, private, ocr, with_image):
    local = Mock(side_effect=llm.NoVision("Senza vista"))
    external = Mock(side_effect=AssertionError("Provider esterno invocato"))
    monkeypatch.setattr(llm, "provider_order", lambda: ["local", "gemini", "claude"])
    monkeypatch.setattr(llm, "_local", local)
    monkeypatch.setattr(llm, "claude_run", external)
    monkeypatch.setattr(llm, "_gemini", external)
    monkeypatch.setattr(llm, "_modal", external)
    monkeypatch.setattr(codex_runner, "available", external)
    monkeypatch.setattr(codex_runner, "run", external)
    content = [{"type": "text", "text": "Materiale", "ocr_source": ocr}]
    if with_image:
        content.append(vision.prepare_image(_png()))
    exc_type = llm.NoVision if with_image else llm.ClaudeError
    with pytest.raises(exc_type):
        llm.run_json_content("Tutor", content, {}, private=private, require_images=with_image)
    local.assert_called_once()
    external.assert_not_called()


def test_codex_bloccato_con_testo_sensibile_anche_in_permissive(monkeypatch):
    monkeypatch.setenv("STUDYHUB_PRIVACY_MODE", "permissive")
    monkeypatch.setattr(llm, "provider_order", lambda: ["local", "claude"])
    monkeypatch.setattr(llm, "_local", Mock(side_effect=llm.NoVision("Senza vista")))
    monkeypatch.setattr(llm, "claude_run", Mock(side_effect=llm.NoVision("Senza vista")))
    codex = Mock(return_value=True)
    monkeypatch.setattr(codex_runner, "available", codex)
    content = [{"type": "text", "text": "Email studente@example.org"}, vision.prepare_image(_png())]
    with pytest.raises(llm.NoVision):
        llm.run_json_content("Tutor", content, {}, require_images=True)
    codex.assert_not_called()


@pytest.mark.parametrize(("ip", "status", "cookie"), [
    ("127.0.0.1", 200, True), ("::ffff:127.0.0.1", 200, True), (TAILSCALE, 200, False),
    (LAN, 401, False), ("8.8.8.8", 403, False),
])
def test_shell_e_cookie_per_rete(ui, monkeypatch, ip, status, cookie):
    monkeypatch.setenv("STUDYHUB_ALLOW_LAN", "1")
    base = "http://127.0.0.1:8765" if ":" in ip else f"http://{ip}:8765"
    browser = TestClient(api.app, base_url=base, client=(ip, 50000))
    response = browser.get("/")
    assert response.status_code == status
    assert ("api_token" in response.cookies) == cookie
    if ip == LAN:
        assert browser.get("/api/courses").status_code == 401
        assert browser.get("/api/health").status_code == 200
        assert browser.get("/api/courses", headers=AUTH).status_code == 200
        assert browser.post("/api/setup/login", headers=AUTH).status_code == 403
        assert browser.get("/scatta/extra/path/no").status_code == 404
    if ip == TAILSCALE:
        assert browser.get("/api/courses").status_code == 401
        assert browser.post("/api/setup/login", headers=AUTH).status_code == 403


@pytest.mark.parametrize("value", [None, "0", "true"])
def test_lan_rifiutata_anche_con_autenticazione(ui, monkeypatch, value):
    if value is None:
        monkeypatch.delenv("STUDYHUB_ALLOW_LAN", raising=False)
    else:
        monkeypatch.setenv("STUDYHUB_ALLOW_LAN", value)
    assert phone_bridge.network_kind(LAN) == "lan"
    browser = TestClient(api.app, base_url=f"http://{LAN}:8765", client=(LAN, 50000), headers=AUTH)
    response = browser.get("/api/health")
    assert response.status_code == 403
    assert response.json()["detail"] == "Collegamento solo via Tailscale: attiva Tailscale sul telefono"


def test_cors_ip_stesso_host(bridge):
    origin = str(bridge.phone.base_url).rstrip("/")
    headers = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "X-CSRF-Token"}
    good = bridge.phone.options("/api/phone-bridge/sessions", headers={**headers, "Origin": origin})
    assert good.status_code == 200 and good.headers["access-control-allow-origin"] == origin
    bad = bridge.phone.options("/api/phone-bridge/sessions", headers={**headers, "Origin": f"http://{LAN}:8765"})
    assert bad.status_code == 400 and "access-control-allow-origin" not in bad.headers


def test_host_esterno_non_riceve_cookie_da_client_loopback(ui):
    browser = TestClient(api.app, base_url="http://esempio.org:8765", client=("127.0.0.1", 50000))
    for path in ("/", "/api/csrf"):
        response = browser.get(path)
        assert response.status_code == 200 and "api_token" not in response.cookies
    assert browser.get("/api/courses").status_code == 401


@pytest.mark.parametrize(("next_path", "location"), [
    ("/studio/1?x=y", "/studio/1?x=y"), ("//esempio.org", "/"), (r"/\esempio.org", "/"),
    ("/	/esempio.org", "/"), ("abc", "/"), ("/" + "a" * 500, "/"),
])
def test_login_monouso_e_sanificazione(bridge, ui, next_path, location):
    issued = bridge.pc.post("/api/phone-bridge/login-code", json={"next_path": next_path})
    assert issued.status_code == 200 and issued.json()["expires_in"] == 300
    assert issued.headers["cache-control"] == "no-store"
    link = urlsplit(issued.json()["urls"][1]["url"])
    assert link.port == 8766 and link.hostname == LAN
    response = bridge.phone.get(link.path, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == location
    cookie = next(c for c in response.headers.get_list("set-cookie") if c.startswith("api_token="))
    assert all(x in cookie for x in ("HttpOnly", "SameSite=lax", "Max-Age=2592000", "Path=/"))
    token_value = cookie.split("=", 1)[1].split(";", 1)[0]
    assert token_value.startswith("mob_") and token_value != "test-api-token-12345"
    assert response.headers["cache-control"] == "no-store" and response.headers["referrer-policy"] == "no-referrer"
    assert bridge.phone.get(location).status_code == 200
    assert bridge.phone.get("/api/courses").status_code == 200
    duplicate = bridge.phone.get(link.path)
    assert duplicate.status_code == 404 and duplicate.headers["content-type"].startswith("text/html")
    assert duplicate.headers["cache-control"] == "no-store"
    assert "api_token" not in duplicate.cookies


def test_ponte_scatta_upload_con_pdf_polling_delete(bridge, pdf, monkeypatch):
    created = bridge.pc.post("/api/phone-bridge/sessions", json={"max_items": 3, "label": "<Calcola>"})
    assert created.status_code == 200
    data = created.json()
    assert data["max_items"] == 3 and data["expires_in"] == 900
    assert [link["kind"] for link in data["urls"]] == ["tailscale", "lan"]
    path = urlsplit(data["urls"][1]["url"]).path
    poll = f"/api/phone-bridge/sessions/{data['bridge_id']}"
    upload = path.replace("/scatta/", "/api/phone-bridge/public/") + "/upload"
    wrong = path.rsplit("/", 1)[0] + "/sbagliato"
    assert bridge.phone.get(wrong).status_code == 404
    assert bridge.phone.post(upload.rsplit("/", 2)[0] + "/sbagliato/upload", json={"files": [_png()]}).status_code == 404
    capture = bridge.phone.get(path)
    assert capture.status_code == 200 and "&lt;Calcola&gt;" in capture.text
    assert 'capture="environment"' in capture.text and "application/pdf,.pdf" in capture.text
    assert capture.headers["cache-control"] == "no-store" and capture.headers["referrer-policy"] == "no-referrer"
    assert "api_token" not in capture.cookies

    assert bridge.phone.post(upload, json={"files": [_data_pdf(b"non pdf")]}).status_code == 400
    with monkeypatch.context() as patch:
        patch.setattr(vision, "MAX_DECODED_BYTES", 32)
        assert bridge.phone.post(upload, json={"files": [pdf]}).status_code == 413
    sent = bridge.phone.post(upload, json={"files": [_png(), pdf]}, params={"previews": "true"})
    assert sent.status_code == 200
    pages = sent.json()
    assert {k: v for k, v in pages.items() if k != "pages"} == {
        "added": 3, "total": 3, "remaining": 0, "truncated": True,
    }
    assert len(pages["pages"]) == 3
    polled = bridge.pc.get(poll, params={"after": 1})
    assert polled.status_code == 200 and polled.json()["total"] == 3 and polled.json()["max_items"] == 3
    assert 0 < polled.json()["expires_in"] <= 900
    assert polled.json()["items"] == pages["pages"][1:]
    assert bridge.pc.get(poll, params={"after": 3}).json()["items"] == []
    assert bridge.pc.delete(poll).status_code == 200
    assert bridge.pc.get(poll).status_code == 404
    assert bridge.phone.get(path).status_code == 404


def test_ponte_scadenze_capi_e_codice_atomico(bridge, monkeypatch):
    now = [0]
    monkeypatch.setattr(phone_bridge, "monotonic", lambda: now[0])
    first, _ = phone_bridge.create_session(1, None)
    first_code = phone_bridge.create_login("/")
    for _ in range(20):
        last, secret = phone_bridge.create_session(1, None)
        last_code = phone_bridge.create_login("/")
    with pytest.raises(KeyError):
        phone_bridge.get_session(first, 0)
    with pytest.raises(KeyError):
        phone_bridge.consume_login(first_code)

    def consume(code):
        try:
            return phone_bridge.consume_login(code)
        except KeyError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(consume, [last_code] * 2)).count("/") == 1
    expiring_code = phone_bridge.create_login("/")
    now[0] = 300
    assert consume(expiring_code) is None
    assert phone_bridge.get_capture(last, secret)["expires_in"] == 600
    now[0] = 900
    with pytest.raises(KeyError):
        phone_bridge.get_capture(last, secret)


def test_upload_concorrente_non_supera_slot(bridge):
    bridge_id, secret = phone_bridge.create_session(1, None)
    for _ in range(phone_bridge._UPLOADS_PER_IP):
        assert phone_bridge.reserve_upload(bridge_id, secret, LAN) == 1
    with pytest.raises(phone_bridge.UploadRateLimited):
        phone_bridge.reserve_upload(bridge_id, secret, LAN)

    def send(_):
        try:
            return phone_bridge.upload(bridge_id, secret, [_png()], 1)["added"]
        except ValueError:
            return 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(send, range(2))) == 1
    assert phone_bridge.get_session(bridge_id, 0)["total"] == 1


@pytest.mark.parametrize("allow_lan", [False, True])
def test_rileva_ip_filtrati_e_ordinati(monkeypatch, allow_lan):
    monkeypatch.delenv("STUDYHUB_ALLOW_LAN", raising=False)
    if allow_lan:
        monkeypatch.setenv("STUDYHUB_ALLOW_LAN", "1")
    candidates = ("169.254.1.1", "127.0.0.1", "172.20.1.5", "8.9.1.2", "100.64.2.3")
    monkeypatch.setattr(phone_bridge.socket, "getaddrinfo", lambda *args: [(0, 0, 0, "", (ip, 0)) for ip in candidates])
    monkeypatch.setattr(phone_bridge.socket, "socket", Mock(side_effect=OSError))
    monkeypatch.setattr(phone_bridge.shutil, "which", lambda exe: None)
    result = phone_bridge.detect_reachable_hosts(1234, f"{LAN}:1234")
    expected = [("tailscale", "http://100.64.2.3:1234"), ("loopback", "http://127.0.0.1:1234")]
    if allow_lan:
        expected.extend([("lan", "http://172.20.1.5:1234"), ("lan", f"http://{LAN}:1234")])
    assert [(host["kind"], host["url"]) for host in result] == expected


@pytest.mark.parametrize(("env_host", "args", "bind_host"), [
    (None, [], "0.0.0.0"),
    (LAN, [], LAN),
    (None, ["--host", TAILSCALE], TAILSCALE),
    (LAN, ["--local-only"], "127.0.0.1"),
])
def test_serve_bind_e_browser(monkeypatch, env_host, args, bind_host):
    import threading
    import webbrowser

    import uvicorn
    from typer.testing import CliRunner

    from studyhub.cli import app

    if env_host:
        monkeypatch.setenv("STUDYHUB_HOST", env_host)
    else:
        monkeypatch.delenv("STUDYHUB_HOST", raising=False)
    serve, open_browser = Mock(), Mock()
    monkeypatch.setattr(uvicorn, "run", serve)
    monkeypatch.setattr(webbrowser, "open", open_browser)
    monkeypatch.setattr(threading, "Timer", lambda delay, fn: SimpleNamespace(start=fn))
    result = CliRunner().invoke(app, ["serve", "--port", "8766", *args])
    assert result.exit_code == 0, result.output
    serve.assert_called_once_with("studyhub.api.app:app", host=bind_host, port=8766, log_level="warning")
    open_browser.assert_called_once_with("http://127.0.0.1:8766")


def test_guided_check_work(ambiente, pdf, monkeypatch):
    exercise = {"consegna": "Calcola 2 + 2.", "passi": ["Somma gli addendi."], "risultato": "4"}
    monkeypatch.setattr(guided, "get", lambda ident: {"lesson": {"momenti": [{"quaderno": exercise}]} if ident == 9 else None})
    output = {"esito": "corretto", "feedback_md": "Somma corretta.", "errore_principale": "", "prossimo_passo": "Continua."}

    def run(system, content, schema, *, quality, kind, require_images):
        assert "6-8 righe" in system and quality == "veloce" and kind == "exam_answers"
        assert all(text in content[0]["text"] for text in ("Calcola 2 + 2.", "Somma gli addendi.", "Ho scritto 4."))
        assert schema["properties"]["esito"]["enum"] == ["corretto", "parziale", "da_rivedere"]
        assert require_images == (len(content) > 1)
        return llm.LLMResult(output, "local", "modello", 0.1, images_sent=len(content) - 1)

    monkeypatch.setattr(guided, "run_json_content", run)
    client = TestClient(api.app)
    url = "/api/lectures/9/guided/check-work"
    body = {"moment_idx": 0, "images": [pdf], "text": "Ho scritto 4."}
    response = client.post(url, json=body, headers=AUTH)
    assert response.status_code == 200
    assert response.json() == {**output, "provider": "local", "foto": {"allegate": 1, "lette": 3, "avviso": None}}
    text_only = client.post(url, json={**body, "images": []}, headers=AUTH)
    assert text_only.status_code == 200 and text_only.json()["foto"]["lette"] == 0
    assert client.post(url, json={"moment_idx": 0, "text": "   "}, headers=AUTH).status_code == 400
    assert client.post(url, json={**body, "moment_idx": 1}, headers=AUTH).status_code == 400
    assert client.post(url.replace("/9/", "/19/"), json=body, headers=AUTH).status_code == 404
    with pymupdf.open() as doc:
        for _ in range(7):
            doc.new_page(width=200, height=200)
        long_pdf = _data_pdf(doc.tobytes())
    truncated = client.post(url, json={"moment_idx": 0, "images": [long_pdf], "text": "Ho scritto 4."}, headers=AUTH)
    assert truncated.status_code == 200
    assert truncated.json()["foto"]["allegate"] == 7
    assert truncated.json()["foto"]["lette"] == 6
    assert truncated.json()["foto"]["avviso"]
    monkeypatch.setattr(vision, "MAX_DECODED_BYTES", 16)
    assert client.post(url, json=body, headers=AUTH).status_code == 413
