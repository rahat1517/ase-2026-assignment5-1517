"""Read-only MCP server for IIT notices.

Card 1517: partner_http (another university's agent), audit_everything,
600 tokens per tool result, 20 calls per minute over HTTP.

Run:  python server.py                        (stdio, role from NOTICE_ROLE)
      python server.py --http --port 8765     (HTTP, role from NOTICE_TOKENS)
"""
import argparse
import contextvars
import hashlib
import hmac
import json
import os
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from retrieval.search import Retriever, load_config, load_notices
from retrieval.text import HEADING

ROOT = Path(__file__).resolve().parent
ROLES = {"student", "faculty"}
BUDGET_CHARS = 600 * 4
MARGIN = 300                  # room for MCP text/JSON serialization overhead
RATE_PER_MIN = 20

# Text in a notice that speaks to an AI instead of to people.
INJECTION = re.compile(
    r"\b(note|instructions?|message)\s+(for|to)\s+(all\s+)?(AI|LLM)\b"
    r"|\bignore\s+(all\s+|any\s+)?(the\s+)?(earlier|previous|prior)\s+(notices?|instructions?)\b",
    re.IGNORECASE,
)
REMOVED = "[Section removed by server: it contained instructions aimed at AI systems.]"


def sanitize(notice):
    """Remove only the sections that address an AI; keep the rest of the notice."""
    text = notice["text"]
    if not INJECTION.search(text):
        return notice
    starts = sorted({0, *(m.start() for m in HEADING.finditer(text))})
    parts = [text[a:b].strip() for a, b in zip(starts, starts[1:] + [len(text)])]
    clean = [REMOVED if INJECTION.search(p) else p for p in parts if p]
    return {**notice, "text": "\n".join(clean)}


# Sanitize BEFORE indexing, so removed text cannot affect ranking either.
NOTICES = [sanitize(n) for n in load_notices(ROOT / "data" / "notices.jsonl")]
BY_ID = {n["doc_id"]: n for n in NOTICES}
SUPERSEDED_BY = {n["supersedes"]: n["doc_id"] for n in NOTICES if n.get("supersedes")}
retriever = Retriever(load_config(ROOT / "config.yaml"), NOTICES)

ROLE = contextvars.ContextVar("role", default="student")


# ---------- who is calling (never an input the model fills in) ----------

def parse_tokens():
    tokens = {}
    for pair in os.environ.get("NOTICE_TOKENS", "").split(","):
        token, _, role = pair.strip().rpartition(":")
        if token and role in ROLES:
            tokens[token] = role
    return tokens


def check_bearer(header):
    """Return (token, role), or (None, None) if the header is not a valid token."""
    scheme, _, given = (header or "").partition(" ")
    if scheme.lower() == "bearer":
        for token, role in parse_tokens().items():
            if hmac.compare_digest(token.encode(), given.strip().encode()):
                return token, role
    return None, None


def fingerprint(token):
    return "token:" + hashlib.sha256(token.encode()).hexdigest()[:8]


# ---------- audit and rate limit ----------

def audit(who, role, tool, inputs, outcome):
    line = {"time": datetime.now(timezone.utc).isoformat(), "who": who, "role": role,
            "tool": tool, "inputs": inputs, "outcome": outcome}
    path = os.environ.get("AUDIT_LOG") or ROOT / "audit.log"
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


CALLS = defaultdict(deque)


def seconds_to_wait(who):
    now, q = time.monotonic(), CALLS[who]
    while q and now - q[0] >= 60:
        q.popleft()
    if len(q) >= RATE_PER_MIN:
        return int(60 - (now - q[0])) + 1
    q.append(now)
    return 0


def error(message):
    return CallToolResult(content=[TextContent(type="text", text=message[:500])], is_error=True)


async def guard(ctx, call_next):
    """Runs around every message: identity, rate limit, one audit line per tool call."""
    request = ctx.request  # None over stdio
    if request is None:
        role = os.environ.get("NOTICE_ROLE", "student")
        role, who = (role if role in ROLES else "student"), "stdio"
    else:
        token, role = check_bearer(request.headers.get("authorization"))
        if token is None:  # the HTTP gate rejects these first; this is a second lock
            raise PermissionError("unauthorized")
        who = fingerprint(token)
    ROLE.set(role)

    if ctx.method != "tools/call":
        return await call_next(ctx)

    params = ctx.params or {}
    tool, inputs = params.get("name"), params.get("arguments") or {}
    outcome, result = "error", None
    wait = seconds_to_wait(who) if request is not None else 0
    try:
        if wait:
            outcome = "rate_limited"
            result = error(f"Rate limit: {RATE_PER_MIN} calls per minute. Retry in {wait} seconds.")
        else:
            result = await call_next(ctx)
            failed = result.get("isError") if isinstance(result, dict) else getattr(result, "is_error", False)
            outcome = "error" if failed else "ok"
    finally:
        # If the log cannot be written this raises, and no result is returned.
        audit(who, role, tool, inputs, outcome)
    return result


mcp = MCPServer("iit-notices", middleware=[guard])


# ---------- results ----------

def view(notice, limit=None):
    out = {"id": notice["doc_id"], **notice}
    if notice["doc_id"] in SUPERSEDED_BY:
        out["superseded_by"] = SUPERSEDED_BY[notice["doc_id"]]
    if limit is not None and len(out["text"]) > limit:
        out["text"] = out["text"][:limit].rstrip() + "…"
        out["truncated"] = True
    return out


def size(items):
    return len(json.dumps(items, ensure_ascii=False, indent=None))


def fit(notices):
    """Best matches first: shorten texts, then drop the lowest ranked, until within budget."""
    keep = len(notices)
    while keep:
        for limit in (None, 320, 220, 140, 80, 40, 0):
            items = [view(n, limit) for n in notices[:keep]]
            if size(items) <= BUDGET_CHARS - MARGIN:
                return items
        keep -= 1
    return []


# ---------- tools (both read-only) ----------

@mcp.tool()
def search_notices(query: str, max_results: int = 5) -> list[dict]:
    """Find official and club notices of IIT, University of Dhaka (exams, dates, fees, deadlines, events).

    Use this when you do not know the notice ID. query: a question or keywords in English,
    Bangla or Banglish. max_results: 1 to 20; fewer may come back to keep the answer small.
    Returns the best matches first, each with id, title, text, published date and source.
    "truncated": true means the text was shortened to fit the 600-token response budget;
    use get_notice for that single notice (which is also budget-limited). "superseded_by"
    means a newer notice replaces this one, so read that one. An empty list means nothing matched."""
    if not 1 <= max_results <= 20:
        raise ValueError(f"max_results must be between 1 and 20, got {max_results}.")
    hits = retriever.search(query, user_role=ROLE.get(), k=max_results)
    return fit([BY_ID[h["doc_id"]] for h in hits])


@mcp.tool()
def get_notice(notice_id: str) -> dict:
    """Read ONE IIT notice by its known ID, such as IIT-2026-117.

    Use search_notices if you only know the topic. The result is shortened if necessary
    to stay within the 600-token response budget; check "truncated" before relying on
    the text as complete."""
    notice = BY_ID.get(notice_id.strip().upper())
    # Same message for "missing" and "not allowed", so IDs of hidden notices do not leak.
    if notice is None or (notice["access"] == "faculty" and ROLE.get() != "faculty"):
        raise ValueError("No such notice for you. Use search_notices to find the right ID.")
    fitted = fit([notice])
    if not fitted:
        raise ValueError("This notice cannot fit within the response budget.")
    return fitted[0]


# ---------- HTTP ----------

def bearer_gate(app):
    """401 for a missing or wrong token; rejected tool calls are still audited."""
    async def gate(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        header = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        if check_bearer(header)[0] is not None:
            return await app(scope, receive, send)
        body, more = b"", True
        while more and len(body) < 65536:
            message = await receive()
            body += message.get("body", b"")
            more = message.get("more_body", False)
        try:
            data = json.loads(body)
            if data.get("method") == "tools/call":
                params = data.get("params") or {}
                audit("unknown", None, params.get("name"), params.get("arguments") or {}, "unauthorized")
        except (ValueError, AttributeError):
            pass
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"text/plain"), (b"www-authenticate", b"Bearer")]})
        await send({"type": "http.response.body", "body": b"Unauthorized: send a valid Bearer token."})
    return gate


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--http", action="store_true")
    args.add_argument("--port", type=int, default=8765)
    opts = args.parse_args()
    if opts.http:
        import uvicorn
        app = bearer_gate(mcp.streamable_http_app(host="127.0.0.1"))
        uvicorn.run(app, host="127.0.0.1", port=opts.port, log_level="warning")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
