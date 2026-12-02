# Security & Stability Review — December 2026

Scope: the whole repository at `master` 087873d (+ e79903e), with emphasis on the
MCP server (`nifi_mcp_server/`), the REST bridge, the chat UI (`api/`, `static/`)
and configuration. Fixes are committed on `main_v1`; open items are listed at the end.

Evidence used: code review, the operator's local logs (`server.log`, `access.log`
covering May–Nov 2026, ~31k NiFi calls across 5 instances), reproductions against
real NiFi 1.28.1 and 2.13.0 containers, and the repository's own integration suite.

---

## 1. Telemetry / data egress

**No hidden telemetry was found.** No analytics, crash-reporting or "phone home"
SDKs are imported; no hidden Unicode or planted instructions exist in prompts,
tool descriptions or `mcp_instructions.txt`.

Outbound destinations that *do* exist, all disclosed here so they can be decided on:

| Destination | Where | What leaves the machine | Recommendation |
|---|---|---|---|
| Configured LLM providers (OpenAI, Anthropic, Gemini, Perplexity) | chat UI, `ask_nifi_expert`, documentation workflow | Prompts incl. NiFi flow details, property values, flowfile content the model read | Expected. Note `config.example.yaml` defaults `expert_help_model` to **Perplexity**; `ask_nifi_expert` sends model-written questions (which can include flow details) there. Disable if flows are confidential. |
| `mermaid.ink` | `api/diagram_api.py` | Full Mermaid diagram source (flow structure, names) | Third-party render service. Render client-side (mermaid.js is already loaded) or drop the endpoint. |
| `cdn.jsdelivr.net` (marked, mermaid) and `fonts.googleapis.com` | `static/` web UI | Browser IP / referrer; scripts loaded **without SRI** | Vendor the files or add `integrity=` hashes. |
| `streamlit` dependency | legacy `nifi_chat_ui` (Streamlit) | Streamlit collects usage stats by default **if** the legacy Streamlit UI is run | Remove the dependency (UI migrated to FastAPI) or set `browser.gatherUsageStats=false`. |
| `google-adk` dependency | `gemini_client.py` | OpenTelemetry instrumentation; no exporter configured by default | Low risk; keep an eye on env vars like `OTEL_EXPORTER_*`. |

## 2. Prompt-injection exposure

Tool results carry attacker-influenceable NiFi data straight into the model:
processor/PG/label names and comments, property values, bulletins, flowfile
attributes and content, and HTTP responses from `invoke_http_endpoint`.
Anyone who can edit a flow (or send data through it) can plant instructions.
On its own that is inherent to the design; what matters is what an injected
model can *do*. Findings, by blast radius:

| # | Issue | Status |
|---|---|---|
| P1 | `export_flow_to_path` / `import_flow_definition` / `replace_process_group_from_file` / `diff_flow_json` accepted **any path** → overwrite arbitrary files (shell rc, keys) or read any JSON file and upload it to NiFi. | **Fixed** — only `.json` under `nifi.flow_file_roots` (default: project root + export dir). |
| P2 | `invoke_http_endpoint` could call cloud metadata (`169.254.169.254`, `metadata.google.internal`) → credential theft via SSRF from the MCP host; it also echoed `Authorization` headers back to the model. | **Fixed** — link-local/metadata blocked, http(s) only, secrets redacted. |
| P3 | Model can create `ExecuteScript` / `ExecuteStreamCommand` processors = code execution **on the NiFi host**. | Open — by design of the tool set. Recommend a configurable deny-list of processor types (and making it the default for production servers). |
| P4 | Phases (`set_nifi_phase`) are callable by the model itself, so they are guidance, not a security boundary. | Open — document as such; enforce read-only per *server* in config instead (e.g. `read_only: true` for prod). |
| P5 | Chat UI renders model output with `marked` (no sanitiser) via `innerHTML` → stored XSS from injected flow text. | Open — add DOMPurify (vendored) around `marked.parse`. |

## 3. Other security findings

| # | Severity | Issue | Status |
|---|---|---|---|
| S1 | High | REST bridge and chat UI: **no authentication**, `__main__` bound `0.0.0.0`, CORS `*` with credentials. Anyone on the LAN — or any website via the browser — could run NiFi tools with the stored credentials and LLM keys. | **Fixed** — loopback by default, local-origin CORS, overridable via `NIFIMCP_BIND_HOST` / `NIFIMCP_ALLOWED_ORIGIN_REGEX`. |
| S2 | High | `/ws` WebSocket accepted any `Origin` (CORS does not cover WebSockets). | **Fixed** — non-local origins closed with 1008. |
| S3 | Medium | `nifi_tokens.json` (bearer tokens) created world-readable; rewritten in place (torn reads). | **Fixed** — atomic 0600 writes; existing files tightened. |
| S4 | Medium | `POST /nifi-servers/{id}/credentials` lets any caller replace/delete stored NiFi credentials. | Mitigated by S1 (local only). Add an auth token if the UI is ever exposed. |
| S5 | Medium | OIDC tokens are sent as both `Authorization` header **and** `__Secure-Authorization-Bearer` cookie. When that cookie is present NiFi's CSRF filter expects a matching `Request-Token` header on mutating calls, which the client never sends → likely source of 403s on writes (the code already notes 403s for the cookie on 1.x basic auth). Needs confirmation on an OIDC-enabled NiFi. | Open — send the header only (also tracked in the NiFi 2 plan). |
| S6 | Low | `tls_verify: false` in the example config. | Open — default to `true`, document CA bundle path option. |
| S7 | Low | Interface debug logs (`nifi_debug.log`, `mcp_debug.log`) record full request/response payloads when levels are lowered to DEBUG — includes property values that may be secrets. | Open — redact sensitive property values before logging. |

## 4. Crash / large-data findings

Correlated with the operator's logs:

* `server.log`: `ReadError('')` on ordinary calls; repeated `404` on `/provenance/{id}/results`;
  stampedes of identical `Error getting auth config` lines in the same millisecond;
  811 NUL bytes (several server processes truncating the same file).
* `access.log`: bursts of **137 req/s** (270 requests in 2 s) against
  `nifi-analysts-prod`; `/flow/process-groups/{id}/controller-services` taking
  **30–50 s** (13 calls ≥ 29 s); `POST /provenance` taking 31.5 s; p99 latency 5 s.

| # | Root cause | Effect | Status |
|---|---|---|---|
| C1 | `NiFiClient._get_client()` **closed the shared httpx client on every call** and built a new one. | Any in-flight request died with `ReadError('')` when another call started (reproduced with a real socket). Also a fresh TLS handshake per request. | **Fixed** — one pooled client, rebuilt only on token change; retired clients closed on `close()`. |
| C2 | Recursive tools fan out with unbounded `asyncio.gather`. | 100+ concurrent requests at NiFi (the 137 req/s bursts), flow-lock contention, 30 s+ responses, client timeouts. | **Fixed** — per-server `max_concurrent_requests` (default 8); excess calls queue client-side. |
| C3 | No auth lock. | N concurrent first calls each hit `/authentication/configuration` + `/access/token` (identical auth errors logged in the same millisecond in `server.log`). | **Fixed** — single-flight authentication. |
| C4 | `config/settings.py` printed ~30 lines to **stdout** at import (and at runtime on unknown server id). | Corrupts the MCP stdio JSON-RPC stream. | **Fixed** — stderr; test asserts stdout is pure JSON-RPC. |
| C5 | Provenance: non-existent `/results` endpoint; 30 s timeout on `POST /provenance`; content loaded fully into memory based on declared size; unbounded page sizes. | 404 noise, orphaned NiFi provenance queries, memory spikes. | **Fixed** — correct result path, 120 s submit timeout, streamed content with 1 MiB hard cap, 500/page caps. |
| C6 | `invoke_http_endpoint` buffered the whole response body. | Memory/context blow-up on large or endless responses. | **Fixed** — 64 KiB default, 1 MiB max. |
| C7 | No cap on tool result size. | Multi-MB results (big flows, shared controller services with hundreds of referencing components) break clients/context. | **Fixed** — `mcp_features.max_tool_result_chars` (default 400k chars) returns an actionable error; plus master's `referencingComponents` trimming. |
| C8 | Recursive controller-service listing included all ancestor groups' services at every level. | Duplicates and the slowest calls in the access log. | **Fixed** — `includeAncestorGroups=false` for the hierarchy walk. |
| C9 | Access-log hook (from master) called `response.aread()`. | Buffered every response fully, undoing C5/C6 streaming caps. | **Fixed** in the merge — timing-only hook. |
| C10 | Multiple server processes write the same log files opened with `mode="w"`. | NUL-filled, truncated logs (seen in `server.log`). | Open — use per-process file names or append mode with rotation. |
| C11 | `ask_nifi_expert` and `/workflows/execute` run blocking (sync) LLM/workflow calls inside async handlers. | Event loop stalls up to 60 s+; MCP pings / other tool calls hang. | Open — wrap in `asyncio.to_thread` or use async clients. |
| C12 | 13 unit tests failed whenever the full unit suite ran (test-order pollution from a module-level `FastMCP` patch). | CI signal useless. | **Fixed** — 173/173 unit tests pass. |

## 5. Verification

* Unit tests: **173 passed** (`uv run pytest tests/unit`).
* Integration suite (`tests/core_operations`, `tests/auto_features`) against real
  NiFi 1.28.1: 169 passed / 14 failed; every failure also fails on unmodified
  `master` (missing tool registration for `get_flowfile_event_details`,
  httpbin.org unreachable from the test sandbox, `test_auto_stop_feature`,
  `test_document_flow_component_details`).
* Live checks against NiFi 1.28.1: provenance tools (trace / list / event content),
  concurrency reproduction, `includeAncestorGroups`.

## 6. Recommended next steps (not done here)

1. P3/P4: per-server `read_only` flag and processor-type deny-list (ExecuteScript,
   ExecuteStreamCommand, ExecuteProcess, InvokeScriptedProcessor…).
2. P5: sanitise rendered markdown (DOMPurify), vendor CDN assets with SRI.
3. S5: header-only bearer auth for OIDC.
4. C10/C11: per-process logs; move blocking calls off the event loop.
5. Replace `mermaid.ink` with client-side rendering.

---

## 7. Follow-up: independent review pass

Seven review agents (readability, security, development patterns, and the
`/simplify` reuse / simplification / efficiency / altitude angles) re-checked the
`main_v1` changes. Applied:

| Finding | Change |
|---|---|
| CSRF still possible: CORS does not block "simple" cross-site POSTs (verified against `/api/chat/` and the credentials endpoint) | `LocalOnlyMiddleware` rejects POST/PUT/PATCH/DELETE with a non-local `Origin` or `Sec-Fetch-Site: cross-site`; cross-site WebSockets handled in the same place. |
| DNS rebinding: no Host-header check (verified) | Host allow-list (`localhost`, `127.0.0.1`, `[::1]`; `NIFIMCP_ALLOWED_HOSTS` to extend). |
| SSRF bypasses: decimal/hex/short IPv4 forms, IPv4-mapped IPv6, trailing dot, missing metadata IPs; decompression bomb under the byte cap; per-read (not total) timeout | Resolve host and check every address; more metadata IPs; `Accept-Encoding: identity`; overall deadline. |
| Default flow roots (project root) covered `nifi_tokens.json`, `.cursor/mcp.json` | Default is the flow export directory only; hidden files/dirs always refused; case-sensitive `.json`. |
| Size guard fired on nested tool-to-tool calls and after side effects, inviting the model to repeat a mutation | Applied only at the outermost call; message states the operation already ran and must not be repeated. |
| Retired httpx clients (and their sockets) accumulated for the whole session | Token change updates the auth header in place on the one pooled client; no retirement. |
| Concurrent 401s could discard a freshly obtained token | Only clear the token the failing request actually used. |
| `pool=None` could wait forever | Bounded pool wait (4× read timeout); `PoolTimeout` no longer retried. |
| `set_nifi_server` closed the live client under in-flight calls and dropped tuning | `NiFiClient.reconfigure()` drains the old client and applies the new server's settings. |
| Token store: leftover read lock with no writer lock; lost updates across processes | Sidecar `.lock` file around read-modify-write; dead code removed. |
| Duplicated logic (capped read loop, clamps, timeout/client construction, CORS wiring, path resolution, client builders) | `read_capped`, `clamp_int`, `NiFiClient._timeout/_new_http_client`, `apply_local_only_policy`, `_resolve_project_path`, `get_nifi_client` → `create_nifi_client`. |
| Access-log lines duplicated into console/server.log; server id from global state | Filtered from those sinks; hooks bound per client with its own server id. |
| `content_too_large` meant two things | Separate `content_truncated` flag. |
| Tests reached into httpx privates, duplicated proxy/config plumbing | Shared fixtures (`no_env_proxy`, `app_config`, `make_nifi_client`) and a `transport=` injection point on `NiFiClient`. |

Skipped (noted for later): sanitising chat-UI HTML (DOMPurify) — still open as P5,
and now the most important remaining web-UI issue; per-REST-request client (pooling and
throttle apply per stdio session / per REST request, not per NiFi server); central
`_request()` helper for all ~70 client methods; redirecting fd 1 at the stdio boundary;
own-group-only services in `document_nifi_flow` (would change documented output);
`referencingComponentsCount` (from master, kept for compatibility).

Verification after this pass: 195 unit tests pass; live probes (33 client operations)
pass on NiFi 1.28.1 and 2.13.0; 200 concurrent calls with 0 failures.
