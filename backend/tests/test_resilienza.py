from datetime import datetime, timedelta
from urllib.request import HTTPRedirectHandler

import pytest

from studyhub.ai import claude_runner, llm
from studyhub.sync.course import _rel_link


def test_pausa(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_runner, "LOCAL_DIR", tmp_path)
    path = tmp_path / "claude-pause.txt"
    path.write_text((datetime.now() + timedelta(days=1)).isoformat())
    with pytest.raises(claude_runner.RateLimited):
        claude_runner.check_budget()
    path.write_text((datetime.now() - timedelta(days=1)).isoformat())
    assert claude_runner.scheduled_pause() is None


def test_host_non_autorizzato(monkeypatch):
    monkeypatch.setattr(llm, "get_local_llm_key", lambda: pytest.fail("host non autorizzato"))
    monkeypatch.setenv("STUDYHUB_LOCAL_LLM", "http://altro:8080")
    assert "http://altro:8080" in llm.local_llm_candidates()
    assert not llm._auth_headers("http://altro:8080")
    assert not llm._auth_headers("http://10.10.10.1:8080@altro:8080")
    assert not llm._auth_headers("http://192.168.10.12:8081")


def test_autorizzazione_router_lan(monkeypatch):
    monkeypatch.setattr(llm, "get_local_llm_key", lambda: "test")
    req = llm._local_request("http://192.168.10.12:8080", "/v1/models")
    assert req.get_header("Authorization") == "Bearer test"


def test_sezione_spostata(tmp_path):
    p = tmp_path / "prima" / "lezione (2)#1.pdf"
    assert _rel_link(p, tmp_path / "dopo") == "../prima/lezione%20%282%29%231.pdf"


def test_redirect_non_inoltra_autorizzazione(monkeypatch):
    monkeypatch.setattr(llm, "get_local_llm_key", lambda: "test")
    req = llm._local_request(llm.FALLBACK_LOCAL_URL, "/health")
    assert req.has_header("Authorization")
    redirect = HTTPRedirectHandler().redirect_request(req, None, 302, "Found", {}, "http://altro:8080/health")
    assert not redirect.has_header("Authorization")
