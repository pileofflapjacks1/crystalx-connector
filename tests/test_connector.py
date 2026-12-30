"""Queue rules, input checks, and the MCP interface over real HTTP."""

import asyncio
import json
import socket
import stat
import threading
import time

import pytest
from mcp import Client

from conftest import INS
from crystalx_connector.datasets import UserError, clean_shelx_text, scan
from crystalx_connector.jobs import JobStore
from crystalx_connector.server import EMBEDDED_HKL, build_http_app, build_server

TOKEN = "t" * 40


@pytest.fixture
def quiet(monkeypatch):
    """Keep jobs queued: these tests are not about running them."""
    monkeypatch.setattr(JobStore, "_work", lambda self: None)


def test_title_is_replaced_and_includes_refused():
    assert clean_shelx_text(INS).startswith("TITL case\n")
    with pytest.raises(UserError, match="includes another file"):
        clean_shelx_text(INS + "+/etc/passwd\n")
    with pytest.raises(UserError, match="CELL"):
        clean_shelx_text("hello")


def test_links_out_of_the_inbox_are_ignored(light_settings, light_add_dataset, tmp_path):
    light_add_dataset("ok")
    (tmp_path / "secret.hkl").write_text("secret")
    (light_settings.inbox / "bad.ins").write_text(INS)
    (light_settings.inbox / "bad.hkl").symlink_to(tmp_path / "secret.hkl")
    assert list(scan(light_settings.inbox)) == ["ok"]


def test_unchanged_data_is_not_run_twice(quiet, light_settings, light_add_dataset):
    store = JobStore(light_settings)
    first, created = store.submit_dataset(light_add_dataset())
    assert created
    assert store.submit_dataset("run1/sample") == (first, False)
    store._update(first["job_id"], state="done")
    assert not store.submit_dataset("run1/sample")[1]
    assert store.submit_dataset("run1/sample", rerun=True)[1]


def test_failed_jobs_can_be_retried(quiet, light_settings, light_add_dataset):
    store = JobStore(light_settings)
    job, _ = store.submit_dataset(light_add_dataset())
    store._update(job["job_id"], state="failed")
    assert store.submit_dataset("run1/sample")[1]


def test_refuses_unknown_and_still_copying(quiet, light_settings, light_add_dataset):
    store = JobStore(light_settings)
    with pytest.raises(UserError, match="No dataset"):
        store.submit_dataset("../../etc/passwd")
    with pytest.raises(UserError, match="still be copying"):
        store.submit_dataset(light_add_dataset(age=1))
    with pytest.raises(UserError, match="No job"):
        store.get("../inbox")


def test_missing_programs_are_named(quiet, light_settings, light_add_dataset, light_repo, monkeypatch):
    monkeypatch.setattr("crystalx_connector.config.shutil.which", lambda tool: None)  # ignore a real PLATON
    tool = light_repo / "scripts" / "platon"
    mode = tool.stat().st_mode
    tool.chmod(stat.S_IRUSR)
    tool.rename(light_repo / "platon.off")
    try:
        with pytest.raises(UserError, match="platon"):
            JobStore(light_settings).submit_dataset(light_add_dataset())
    finally:
        (light_repo / "platon.off").rename(tool)
        tool.chmod(mode)


def test_http_needs_token_and_serves_a_whole_job(settings, add_dataset):
    import httpx2
    import uvicorn
    from mcp.client.streamable_http import streamable_http_client

    add_dataset()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    app = build_http_app(build_server(settings), TOKEN)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}/mcp"
    assert httpx2.post(url, json={}).status_code == 401
    assert httpx2.post(url, json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401

    async def session():
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=30)
        async with Client(streamable_http_client(url, http_client=http)) as client:
            async def call(tool, **arguments):
                result = await client.call_tool(tool, arguments)
                text = result.content[0].text
                return text if result.is_error else json.loads(text)

            tools = (await client.list_tools()).tools
            assert all(t.title and t.annotations for t in tools)
            assert (await call("check_setup"))["full_analysis_ready"]
            dataset = (await call("list_datasets", only_new=True))["datasets"][0]["dataset"]
            job = await call("start_analysis", dataset=dataset)
            assert job["started"] is True
            assert "has no results" in await call("get_review", job_id=job["job_id"])
            for _ in range(600):
                status = await call("get_job", job_id=job["job_id"])
                if status["state"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.2)
            assert status["state"] == "done", status
            review = await call("get_review", job_id=job["job_id"])
            assert review["needs_checking"] and review["formula"]
            assert "CELL" in (await call("get_result_file", job_id=job["job_id"], file="ins"))["text"]
            assert (await call("list_datasets", only_new=True))["total"] == 0
            assert (await call("start_analysis", dataset=dataset))["started"] is False
            assert "No dataset" in await call("start_analysis", dataset="nope")

    asyncio.run(session())
    server.should_exit = True


def test_short_tokens_are_refused():
    with pytest.raises(SystemExit):
        build_http_app(None, "short")


def test_programs_that_cannot_start_are_named(light_settings, light_repo):
    assert light_settings.cannot_start() == []
    tool = light_repo / "scripts" / "shelxt"
    original = tool.read_text()
    tool.write_text("#!/bin/sh\nkill -9 $$\n")  # what a macOS security block looks like
    try:
        assert light_settings.missing("full") == []
        assert [p.split(":")[0] for p in light_settings.cannot_start()] == ["shelxt"]
    finally:
        tool.write_text(original)


def test_embedded_reflections_are_removed():
    cif = "data_x\n_shelx_res_file\n;\nTITL x\n;\n_shelx_hkl_file\n;\n  1 0 0 1.0 0.1\n;\n_shelx_hkl_checksum 5\n"
    text, count = EMBEDDED_HKL.subn(r"\1 ?", cif)
    assert count == 1 and "1 0 0" not in text
    assert "TITL x" in text and "_shelx_hkl_checksum 5" in text
