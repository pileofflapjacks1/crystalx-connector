"""HTTP Origin settings; these tests do not need CrystalX."""

import asyncio
import json
import sys

import httpx2
import pytest
import uvicorn

from crystalx_connector import server as connector
from crystalx_connector.config import Settings

TOKEN = "t" * 40
INITIALIZE = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-03-26", "capabilities": {},
               "clientInfo": {"name": "test", "version": "1"}},
}


@pytest.fixture
def origins_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("CRYSTALX_ALLOWED_ORIGINS", raising=False)
    return Settings(inbox=tmp_path / "inbox", jobs=tmp_path / "jobs", inference_repo=tmp_path / "missing")


def statuses(app, origins, token=TOKEN):
    async def run():
        results = []
        async with app.app.router.lifespan_context(app.app):
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app),
                                          base_url="http://127.0.0.1:8765") as client:
                for origin in origins:
                    headers = {"Accept": "application/json, text/event-stream",
                               "Content-Type": "application/json"}
                    if token is not None:
                        headers["Authorization"] = f"Bearer {token}"
                    if origin is not None:
                        headers["Origin"] = origin
                    response = await client.post("/mcp", content=json.dumps(INITIALIZE), headers=headers)
                    results.append(response.status_code)
        return results
    return asyncio.run(run())


def test_default_origins_are_unchanged(origins_settings):
    app = connector.build_http_app(connector.build_server(origins_settings), TOKEN)
    assert statuses(app, ["https://claude.ai", "https://client.example.org", None]) == [200, 403, 200]


def test_environment_sets_allowed_origins(origins_settings, monkeypatch):
    monkeypatch.setenv("CRYSTALX_ALLOWED_ORIGINS", " https://client.example.org, https://other.example.org:8443 ")
    app = connector.build_http_app(connector.build_server(origins_settings), TOKEN)
    assert statuses(app, ["https://client.example.org", "https://other.example.org:8443",
                          "https://claude.ai", None]) == [200, 200, 403, 200]


def test_configured_origins_still_need_the_token(origins_settings, monkeypatch):
    monkeypatch.setenv("CRYSTALX_ALLOWED_ORIGINS", "https://client.example.org")
    app = connector.build_http_app(connector.build_server(origins_settings), TOKEN)
    assert statuses(app, ["https://client.example.org"], token=None) == [401]


@pytest.mark.parametrize("value", ["", " , ", "https://client.example.org,", "*", "ftp://client.example.org",
                                   "https://client.example.org/mcp", "https://*.example.org",
                                   "https://client.example.org:bad"])
def test_invalid_origins_are_refused(origins_settings, monkeypatch, value):
    monkeypatch.setenv("CRYSTALX_ALLOWED_ORIGINS", value)
    with pytest.raises(SystemExit, match="CRYSTALX_ALLOWED_ORIGINS"):
        connector.build_http_app(connector.build_server(origins_settings), TOKEN)


@pytest.mark.parametrize("extra, expected", [
    ([], [200, 403]),
    (["--allowed-origins", "https://cli.example.org"], [403, 200]),
])
def test_cli_overrides_environment(origins_settings, monkeypatch, extra, expected):
    monkeypatch.setenv("CRYSTALX_ALLOWED_ORIGINS", "https://client.example.org")
    monkeypatch.setenv("CRYSTALX_CONNECTOR_TOKEN", TOKEN)
    monkeypatch.setattr(connector.Settings, "from_env", classmethod(lambda cls: origins_settings))
    monkeypatch.setattr(sys, "argv", ["crystalx-connector", "--http", *extra])
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append((app, kwargs)))
    connector.main()
    app, kwargs = calls[0]
    assert kwargs["host"] == "127.0.0.1"
    assert statuses(app, ["https://client.example.org", "https://cli.example.org"]) == expected
