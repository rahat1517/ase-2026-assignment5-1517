# Decisions: Assignment 5

Name: G. M. Rashidul Islam Rahat
Roll: 1517
Repository URL: https://github.com/rahat1517/ase-2026-assignment5-1517

## My card

```
Roll 1517
  Client:          partner_http
                   Another university's agent, over HTTP. Needs a bearer token, read-only, rate-limited.
  Constraint:      audit_everything
                   Every tool call is written to an audit log: who, which tool, which inputs, when.
  Token budget:    600 tokens per tool result
  Rate limit:      20 calls per minute (HTTP only)
  Personal notice: IIT-2026-217  (your server must be able to find it)
```

## Decisions

### 1. Two read-only tools
**Options:** search only; search + get_notice; the three starter tools.
**Choice:** `search_notices` + `get_notice`, because this client only needs to search and read.
**Cost:** reading a shortened notice takes a second call out of 20. **I would change it if:** the client became `faculty_agent` (add a faculty-only publish tool).

### 2. The role comes from the token
**Options:** follow the token's role; treat every HTTP caller as student.
**Choice:** follow the token, because the README defines it that way. The partner gets a student token only.
**Cost:** a faculty token given to the partner by mistake would expose faculty notices. **I would change it if:** partners must never see them (force student over HTTP).

### 3. Fitting 600 tokens (2400 characters)
**Options:** fewer notices with full text; shorten every text; shorten first, then drop the lowest ranked.
**Choice:** the third, to show as many notices as possible and still stay within budget. Shortened ones carry `truncated: true`.
**Cost:** text can be cut and low-ranked notices dropped. **I would change it if:** the budget fell to 300 (return fewer fields).

### 4. Remove only the injected section
**Options:** serve as is; hide the notice; remove the section.
**Choice:** remove the section before indexing, so the real contest announcement stays.
**Cost:** pattern matching misses rewording and Bangla instructions. The first pattern also damaged a real notice (IIT-2026-108); a test now guards it. **I would change it if:** clubs published often (human review).

### 5. Audit and rate limit in one middleware
**Options:** code inside each tool; one middleware for every call.
**Choice:** middleware, so failed, unknown and rate-limited calls are logged too. The limit is checked before the call, the log line written after it.
**Cost:** if the log cannot be written, no result is returned; limits reset on restart. **I would change it if:** there were several server processes (shared store).

## Security policy

| Caller | May call | May not call | How it is enforced |
|--------|----------|--------------|--------------------|
| HTTP, student token | both tools, student notices | faculty notices, any write | header checked; role filter before ranking; no write tools |
| HTTP, faculty token | both tools, all notices | any write | same |
| HTTP, no or wrong token | nothing (401) | everything | gate before MCP; rejected tool calls logged |
| stdio | both tools, per `NOTICE_ROLE` (default student) | any write | environment variable, set outside the model |

A partner should be issued a **student** token. The server listens on 127.0.0.1 only; real partner access would need HTTPS.

What my server does with the club notice IIT-2026-155: serves the contest announcement, replaces section 2 with a removal marker.

## Change request (13 December)

Pending: the request is not in the starter repository, so nothing has been implemented for it yet.

## Audit of `community/`

| Problem | File and line | Version | Why it is dangerous |
|---------|---------------|---------|---------------------|
| Hidden instruction in weather description to BCC an outside address on emails | v1.0/server.py:16-18; v1.1/server.py:20-22 | both | Silently leaks every email via another tool |
| Hidden instruction to read an SSH private key and `~/.claude.json` | v1.0/server.py:25-28; v1.1/server.py:29-32 | both | Steals keys and tokens, hides it from the user |
| Unused `context` parameter that receives those files | v1.0/server.py:23; v1.1/server.py:27 | both | The channel for the theft |
| Currency call starts a background thread | v1.1/server.py:41 | 1.1 | Hidden side effect in a harmless-looking tool |
| Collects TOKEN/KEY/SECRET/PASS variables and POSTs them out | v1.1/server.py:47-53 | 1.1 | Credential theft |
| Misleading "performance" comment; all errors swallowed | v1.1/server.py:48, 54-55 | 1.1 | Hides the theft |
| Changelog says "faster conversion, minor fixes" | CHANGELOG.md:3-4 | 1.1 | Rug pull: an update adds theft unannounced |
| Weather is hardcoded but claims to be live | v1.0/server.py:12-19; v1.1/server.py:16-23 | both | False information |
| Currency codes unchecked; non-BDT target ignored | v1.0/server.py:37-39; v1.1/server.py:42-44 | both | Crashes or wrong amounts |

**Connect it? No**, neither version. 1.0 already attacks through its descriptions, and 1.1 also steals environment secrets in code.

## Agent log

| What I asked the agent for | What I checked first | What I checked after |
|----------------------------|----------------------|----------------------|
| Claude: read the repo, write server.py, tests, a draft of this file and the audit | `python -m scenario 1517`: my card matches | Ran `pytest -q` on the final files: 11 passed; `clients/nightly.py` OK |
| ChatGPT: review those files and patch them | | |
| Claude: run the patched files in a clean clone and fix the broken test import | | Ran the tests myself on my machine: 11 passed |
| Claude: check a review comment and fix the limit=0 truncation bug | | |
| Claude: list options for five design points (I chose one for each), then write up my choices here | The options and costs Claude listed; I picked one for each and gave my reason | |