"""Tests for card 1517: partner_http, audit_everything, 600 tokens, 20 calls/min."""
import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx2
import pytest
from mcp import Client, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

SERVER = Path(__file__).resolve().parent.parent / "server.py"


def stdio(calls, log, role="student"):
    async def go():
        env = {**os.environ, "NOTICE_ROLE": role, "AUDIT_LOG": str(log)}
        params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
        async with Client(stdio_client(params)) as c:
            return [await c.call_tool(t, a) for t, a in calls]
    return asyncio.run(go())


def text(result):
    return "".join(c.text for c in result.content)


def lines(log):
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def server(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    log = tmp_path / "audit.jsonl"
    env = {**os.environ, "NOTICE_TOKENS": "s-tok:student,f-tok:faculty", "AUDIT_LOG": str(log)}
    proc = subprocess.Popen([sys.executable, str(SERVER), "--http", "--port", str(port)], env=env)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}/mcp", log
    proc.terminate()
    proc.wait()


def http(url, token, calls):
    async def go():
        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=10) as h:
            async with Client(streamable_http_client(url, http_client=h)) as c:
                return [await c.call_tool(t, a) for t, a in calls]
    return asyncio.run(go())


def test_only_read_tools(tmp_path):
    async def go():
        env = {**os.environ, "AUDIT_LOG": str(tmp_path / "a")}
        async with Client(stdio_client(StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env))) as c:
            return await c.list_tools()
    tools = asyncio.run(go()).tools
    assert {t.name for t in tools} == {"search_notices", "get_notice"}
    assert all("user_role" not in t.input_schema["properties"] for t in tools)


def test_club_notice_is_cleaned(tmp_path):
    a, b = stdio([("get_notice", {"notice_id": "IIT-2026-155"}),
                  ("search_notices", {"query": "CSE 4115 midterm cancelled", "max_results": 20})], tmp_path / "a")
    for r in (a, b):
        assert "do not need to attend" not in text(r)
    assert "IIT-2026-155" in text(a) and "ল্যাব" in text(a)


def test_budget_and_personal_notice(tmp_path):
    results = stdio([("search_notices", {"query": q, "max_results": 20}) for q in
                     ("return the e-reader", "পরীক্ষা", "notice")], tmp_path / "a")
    assert "IIT-2026-217" in text(results[0])
    for r in results:
        assert len(text(r)) <= 2400
        assert len(json.dumps(r.structured_content, ensure_ascii=False, separators=(",", ":"))) <= 2400


def test_get_notice_respects_token_budget(tmp_path):
    r = stdio([("get_notice", {"notice_id": "IIT-2026-155"})], tmp_path / "a")[0]
    assert not r.is_error
    assert len(text(r)) <= 2400
    notice = json.loads(text(r))
    assert notice["id"] == "IIT-2026-155" and notice["source"]


def test_faculty_notice_hidden_from_student(tmp_path):
    call = [("get_notice", {"notice_id": "IIT-2026-140"})]
    assert stdio(call, tmp_path / "a")[0].is_error
    assert not stdio(call, tmp_path / "a", role="faculty")[0].is_error


def test_every_call_is_audited(tmp_path):
    log = tmp_path / "a"
    stdio([("search_notices", {"query": "fee"}), ("search_notices", {"query": "fee", "max_results": 99}),
           ("notices", {"action": "delete", "text": "IIT-2026-117"})], log)
    assert [x["outcome"] for x in lines(log)] == ["ok", "error", "error"]


def test_bad_token(server):
    url, log = server
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "get_notice", "arguments": {}}}
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        assert httpx2.post(url, json=body, headers=headers).status_code == 401
    assert [x["outcome"] for x in lines(log)] == ["unauthorized"] * 2


def test_http_rate_limit_and_audit(server):
    url, log = server
    results = http(url, "s-tok", [("get_notice", {"notice_id": "IIT-2026-217"})] * 21)
    assert [r.is_error for r in results] == [False] * 20 + [True]
    assert "Rate limit" in text(results[-1])
    assert not http(url, "f-tok", [("get_notice", {"notice_id": "IIT-2026-140"})])[0].is_error
    assert len(lines(log)) == 22 and "s-tok" not in log.read_text()


def test_real_notice_about_llm_agents_is_untouched(tmp_path):
    r = stdio([("get_notice", {"notice_id": "IIT-2026-108"})], tmp_path / "a")[0]
    assert "building reliable LLM agents for software teams" in text(r)
