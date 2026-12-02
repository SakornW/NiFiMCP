# NiFi 2.x Support — Findings and Plan

Branch: `feature/nifi-v2` (from `main_v1`). Target: work against NiFi 2.x
(tested 2.13.0) **while keeping NiFi 1.x (1.23–1.28) working** — the same
server config can point at both.

## 1. What was tested

Real containers in the dev sandbox: `apache/nifi:1.28.1` and `apache/nifi:2.13.0`
(single-user auth, HTTPS).

* **Client API probe** (`NiFiClient` methods end-to-end on 2.13): authenticate,
  root PG, create PG/processors/connection, list processors/connections,
  PG flow, status snapshot, bulletins, search, processor & service type lists,
  controller service create/enable/disable/list, parameter contexts, PG
  start/stop, queue listing, provenance query, flow download, upload, replace,
  labels, purge. **All REST calls succeeded.** The REST API surface this server
  uses is effectively unchanged between 1.28 and 2.13 for username/password auth.
* **Integration suite** (`tests/core_operations`, `tests/auto_features`):
  1.28 → 169 passed / 14 failed; 2.13 → 167 passed / 16 failed. The 14 are
  pre-existing (fail on `master` too). The two 2.13-only failures are in the
  trio variants only (`test_delete_controller_service[trio]`,
  `test_create_processor_with_invalid_property_name_service_reference[trio]`)
  — the asyncio variants pass, so these look like timing/state flakiness and
  need a closer look rather than an API break.
* **Type catalogue diff** (`/flow/processor-types`, `/flow/controller-service-types`):
  2.13 image has 294 processor types vs 364 on 1.28 (**104 removed / 34 added**)
  and 128 vs 125 controller services (**31 removed / 34 added**).
* **Cross-version upload**: a 1.28 flow definition uploads into 2.13 *successfully*
  but removed types become ghost components (`extensionMissing: true`,
  "Missing Processor"), e.g. `Base64EncodeContent`, `ConsumeKafka_2_6`,
  `DistributedMapCacheClientService`.

**Scope caveat:** "succeeded" means the endpoints this server already uses behave the
same on 2.13. It does **not** mean the MCP works flawlessly on 2.x (see §2), nor that
it covers the NiFi 2.x API (see §6: about 68 of 380 operations).

**Conclusion:** the breakage is not the HTTP API — it is (a) the *component
vocabulary* the model uses and (b) behaviour around it. The plan focuses there.

## 2. Breaking changes that affect this project

| Area | NiFi 1.x | NiFi 2.x | Impact here |
|---|---|---|---|
| Removed processors | `GetHTTP`, `PostHTTP`, `Base64EncodeContent`, `HashContent`, `HashAttribute`, `EncryptContent`, `ConvertJSONToSQL`, `ConvertAvroToJSON`, `ConsumeKafka_2_6`/`PublishKafka_2_6`, `PutElasticsearchHttp*`, `GetTCP`, `ListenRELP`, `QueryDNS`, `ExecuteStateless`, … | gone or replaced: `InvokeHTTP`, `EncodeContent`, `CryptographicHashContent`, `EncryptContentAge`/`EncryptContentPGP`, `PutDatabaseRecord`, `ConvertRecord`, `ConsumeKafka`/`PublishKafka` + `Kafka3ConnectionService`, `PutElasticsearchJson`/`Record` | Model (trained mostly on 1.x examples) picks removed types → NiFi error or ghost components. |
| Not bundled in the convenience image | HDFS, Parquet, HBase, Cassandra, Couchbase, Solr, Azure v1 blob/queue, Kudu, … | Must be added as extra NARs | Same symptom as removed; message should say "not installed" rather than "doesn't exist". |
| Removed services | `DistributedMapCacheClientService`/`Server`, `DistributedSetCache*`, `KafkaRecordSink_2_6`, `HortonworksSchemaRegistry`, `KeytabCredentialsService`, … | `MapCacheClientService`/`MapCacheServer`, `SetCache*`, `KafkaRecordSink`, Kerberos user services | Same as above. |
| Scripting | `ExecuteScript` engines: Clojure, ECMAScript, Groovy, lua, python, ruby (verified 1.28) | **Clojure, Groovy only** (verified 2.13); Python via native Python processors | `ExecuteScript` with `Script Engine=python` creates fine but is **invalid**. Guidance must change. |
| Variable Registry | `${var}` from PG variables | Removed → Parameter Contexts `#{param}` | Code does not use the registry API (good). Guidance/docs should never suggest variables. |
| Templates | `/templates` API | Removed → flow definitions | Not used (good). |
| Scheduling | `TIMER_DRIVEN`, `CRON_DRIVEN`, `EVENT_DRIVEN` | Verified 2.13: `EVENT_DRIVEN` → HTTP 400 "Value must be one of [TIMER_DRIVEN, CRON_DRIVEN, AUTO]" | Validate/strip in `update_processor_config`. |
| Auth / CSRF | `__Secure-Authorization-Bearer` cookie + `Request-Token` | Same model, stricter | OIDC path sends the cookie *and* the header; drop the cookie (see review S5). Needs an OIDC 2.x test instance. |
| `/access/config` | present | removed (401) | Not used by the client (uses `/authentication/configuration`) — keep it that way. |
| Python processors | n/a | Types with Python bundles; first use triggers environment setup (slow) | Creation can take minutes on first use → needs longer timeout / clear status message. |
| Execution engine / stateless groups | n/a | `executionEngine` on PGs | Optional: expose in PG details. |

## 3. Plan

### Phase 1 — Version awareness (foundation)
1. `NiFiClient.get_nifi_version()` via `GET /flow/about` (cached per client);
   expose `nifi_version` and `major_version` in `get_nifi_session_info`,
   `list_nifi_servers`, and the REST `/config/nifi-servers`.
2. Per-server `nifi_major_version` override in `config.yaml` (for proxies that block `/flow/about`).
3. Unit tests with recorded `/flow/about` payloads from 1.28 and 2.13.

### Phase 2 — Component vocabulary
1. `nifi_mcp_server/compat/type_migrations.py`: a table of 1.x → 2.x replacements
   (processors and services) with notes on required changes
   (e.g. `ConsumeKafka_2_6` → `ConsumeKafka` + `Kafka3ConnectionService`).
   Seed from the diff in §1 (reproduce by comparing `GET /flow/processor-types`
   and `/flow/controller-service-types` between the two containers in §5).
2. In `create_nifi_processors` / `create_controller_services` /
   `create_nifi_flow_from_definition`: before calling NiFi, check the requested
   type against the live `/flow/processor-types` (cached) and, if missing,
   return a structured error with the suggested replacement instead of the raw
   NiFi 400.
3. `lookup_nifi_processor_types`: tag results with `available_on_this_server`
   and attach replacement hints for legacy names.
4. Update `processor_categories.py` and `workflows/nodes/io_extraction.py` with
   the 2.x names (`ConsumeKafka`, `PublishKafka`, `EncodeContent`,
   `CryptographicHashContent`, `MapCacheClientService`, …) — keep the 1.x
   names so 1.x flows still categorise.

### Phase 3 — Migration tooling
1. New tool `check_flow_compatibility(path | process_group_id, target_server)`:
   scans a flow definition (file or live PG) for types missing on the target
   NiFi, `EVENT_DRIVEN` scheduling, `ExecuteScript` with removed engines,
   variable references `${…}` that came from the variable registry, and
   reports replacements. Read-only.
2. `import_flow_definition` / `replace_process_group_from_file`: run the check
   first and refuse (or require `allow_missing_extensions=true`) instead of
   silently creating ghost components.

### Phase 4 — Behavioural fixes
1. Scheduling: reject `EVENT_DRIVEN` on 2.x with a clear message.
2. `ExecuteScript`: on 2.x, steer to Groovy; validate `Script Engine`.
3. OIDC: header-only bearer; add a test against an OIDC-enabled 2.x (Keycloak
   container) before merging.
4. Python processors: longer creation/validation wait with progress message.
5. Investigate the two trio-only integration failures on 2.13.

### Phase 5 — Guidance & docs
1. `mcp_instructions.txt` and `nifi_chat_ui/system_prompt.md`: version-aware
   rules ("call `get_nifi_session_info` first; on 2.x never use … ; use
   Parameter Contexts, not variables").
2. README: state supported versions and the 1.x→2.x caveats.

### Phase 6 — CI
1. GitHub Actions job matrix: unit tests + integration suite against
   `apache/nifi:1.28.1` and `apache/nifi:2.x` service containers
   (single-user auth). The sandbox runs above show this works in ~10 min each.
2. Mark the httpbin-dependent tests to use a local echo server instead.

## 4. Order & sizing

| Phase | Size | Depends on |
|---|---|---|
| 1 Version awareness | S | — |
| 2 Vocabulary | M | 1 |
| 3 Migration tooling | M | 1, 2 |
| 4 Behaviour | M | 1 |
| 5 Guidance | S | 1, 2 |
| 6 CI | S–M | — (can start now) |

## 5. Reproducing the findings

```bash
docker run -d --name nifi1 -p 8443:8443 \
  -e SINGLE_USER_CREDENTIALS_USERNAME=admin -e SINGLE_USER_CREDENTIALS_PASSWORD=adminpassword123 \
  apache/nifi:1.28.1
docker run -d --name nifi2 -p 9443:8443 -e NIFI_WEB_PROXY_HOST=localhost:9443 \
  -e SINGLE_USER_CREDENTIALS_USERNAME=admin -e SINGLE_USER_CREDENTIALS_PASSWORD=adminpassword123 \
  apache/nifi:2.13.0
```

Configure both in `config.yaml` (`tls_verify: false`), start the REST bridge
(`uvicorn nifi_mcp_server.server:app --port 8001`) and run
`MCP_SERVER_PORT=8001 NIFI_TEST_SERVER_ID=<id> uv run pytest tests/core_operations tests/auto_features`.


## 6. API coverage vs NiFi 2.13 — what is missing, and why it matters

Measured against the OpenAPI spec shipped in the 2.13 container
(`docs/rest-api/swagger.json`): **380 operations; this MCP server uses ~68 (≈18%)**.
Every endpoint it uses still exists in 2.13. Coverage by area (used / total):

| Area | Used | Area | Used |
|---|---|---|---|
| Process groups | 21/34 | Versions (registry / version control) | **0/20** |
| Flow (`/flow/...`) | 10/68 | Controller (registry clients, NARs, flow-analysis rules, cluster) | **0/46** |
| FlowFile queues | 6/8 | Connectors (new in 2.x) | **0/49** |
| Processors | 4/18 | Parameter providers | **0/16** |
| Controller services | 4/14 | Reporting tasks | **0/12** |
| Parameter contexts | 3/14 | Remote process groups / site-to-site | **0/20** |
| Provenance + events | 4/13 | Snippets, funnels, counters, diagnostics | **0/11** |
| Ports, connections, labels | 14/16 | Tenants / policies / access | 2/20 |

### 6.1 Gaps that matter most for pipeline development (proposed tools)

Ranked by value for building, testing and promoting flows with an agent.

| # | Missing API | Example use case in pipeline development | Proposed tool(s) |
|---|---|---|---|
| 1 | **Version control** — `/versions/process-groups/{id}` (start/stop/commit/update/revert), `/versions/update-requests`, `/process-groups/{id}/local-modifications`, `/controller/registry-clients` | "Commit my changes to the `orders-ingest` flow with message X", "what did I change since the last commit?", "upgrade UAT to v14 of the flow", "revert the PG to the last committed version". Today flows can only be exported/imported as files; a registry (NiFi Registry, or GitHub/GitLab registry clients in 2.x) is how teams promote dev → UAT → prod. | `get_version_control_status`, `list_local_changes`, `commit_flow_version`, `change_flow_version`, `revert_local_changes`, `list_registry_clients/buckets/flows` |
| 2 | **Parameter context lifecycle** — `POST /parameter-contexts`, `/parameter-contexts/{id}/update-requests`, `/validation-requests`, assets | "Create `orders-dev` / `orders-uat` contexts with the same keys, different values", "change `db.url` and see which processors will be restarted/invalid first", upload a JDBC driver or truststore as a parameter **asset** (2.x). Currently only list/get/bind exist. | `create_parameter_context`, `update_parameters` (async request, with validation preview), `upload_parameter_asset` |
| 3 | **Config verification & analysis** — `/processors/{id}/config/verification-requests`, same for controller services / parameter providers / registry clients; `/config/analysis` | "Before starting, verify the `PutDatabaseRecord` can actually connect" — NiFi runs the component's own connectivity checks (DB login, S3 bucket access, Kafka brokers) and reports per-step results. Turns build → start → read bulletins → fix loops into a single pre-flight. | `verify_component_config` |
| 4 | **Flow analysis rules** — `/controller/flow-analysis-rules`, `/flow/flow-analysis/results/{pg}` | Enforce team standards automatically: "no `ExecuteStreamCommand`", "back-pressure must be set", "no processors in root". The agent runs analysis after building and fixes violations before review. | `list_flow_analysis_results`, `manage_flow_analysis_rule` |
| 5 | **Component state** — `/processors/{id}/state`, `/state/clear-requests` (also CS, reporting tasks) | Re-ingest testing: "clear the `ListS3`/`QueryDatabaseTableRecord` state so it re-lists everything", inspect the last max-value column or listing timestamp when debugging "why didn't it pick up new rows". | `get_component_state`, `clear_component_state` |
| 6 | **Copy / paste / snippets** — `/process-groups/{id}/copy`, `/paste`, `/snippets` (move into new PG) | "Duplicate this sub-flow for the second region", "wrap these 6 processors into a new process group" (refactoring), clone a PG into a sandbox to experiment safely. | `copy_components`, `paste_components`, `group_components_into_pg` |
| 7 | **Funnels** — `/process-groups/{id}/funnels`, `/funnels/{id}` | Common pattern for merging many failure relationships into one error path; flows built by the agent currently cannot use them, and documenting existing flows that use funnels loses those edges. | add `funnel` to `create_nifi_*`/`delete_nifi_objects`/listing |
| 8 | **Status history & statistics** — `/flow/processors/{id}/status/history`, `/flow/connections/{id}/statistics`, `/flow/process-groups/{id}/status/history` | Performance tuning: "throughput and back-pressure trend of this connection over the last hour", predicted time to back-pressure (connection statistics), before/after comparison when changing concurrency or batch size. | `get_status_history`, `get_connection_statistics` |
| 9 | **Provenance lineage & replay** — `/provenance/lineage`, `/provenance-events/replays`, `/provenance-events/latest/{componentId}` | Debug splits/merges with a full lineage graph instead of event lists; "replay this failed flowfile after my fix" for fast iterate-and-retest; `latest/{componentId}` is a cheap way to inspect the last few events without a heavy query. | `get_flowfile_lineage`, `replay_provenance_event`, `get_latest_events` |
| 10 | **Processor diagnostics, backlog, bulletin clear, thread terminate** — `/processors/{id}/diagnostics`, `/backlog-requests`, `/bulletins/clear-requests`, `DELETE /processors/{id}/threads` | Stuck processor: see thread dumps/active tasks; terminate hung threads instead of restarting NiFi; clear stale bulletins after a fix so the next status check is clean; backlog of `ConsumeKafka`/`ListS3` sources. | `get_processor_diagnostics`, `terminate_processor_threads`, `clear_bulletins` |
| 11 | **Empty-all-connections & stop-sources** — `/process-groups/{id}/empty-all-connections-requests`, `PUT /flow/process-groups/{id}/sources` | Test reset in one call (currently purge iterates connections); "drain mode": stop only sources and let in-flight data finish before a change. | use in `purge_flowfiles`; `stop_sources` |
| 12 | **Component definitions** — `/flow/processor-definition/...`, `/flow/controller-service-definition/...`, `/processors/{id}/descriptors` | Give the model accurate property names, allowable values and dependencies for the **installed** version (fixes guessed/1.x property names on 2.x). | `describe_component_type` |
| 13 | **NAR manager** (2.x) — `/controller/nar-manager/nars` | "Which extension bundles are installed?", upload a custom/Python NAR to dev — key for the removed/unbundled types in §2. | `list_installed_nars` (read-only first) |
| 14 | **Parameter providers** — `/parameter-providers/...` | Pull secrets/config from Vault, AWS Secrets Manager, etc. into parameter contexts and re-fetch after rotation. | `fetch_and_apply_parameters` |
| 15 | **Connectors** (new in 2.x) | Packaged, step-configured integrations; managing them from the agent once the feature stabilises. | later |

### 6.2 Lower priority for pipeline development

* **Reporting tasks, controller-level services, controller config, cluster nodes,
  system diagnostics, counters, JMX metrics** — operations/admin. Read-only
  `get_system_diagnostics` (heap, repositories usage) is cheap and useful when a flow
  "crashes NiFi"; mutating admin endpoints should stay out of an LLM tool set.
* **Remote process groups / site-to-site** — needed only for multi-instance flows; add
  listing for documentation completeness first.
* **Tenants, policies, access** — keep out of scope (security-sensitive).

### 6.3 Suggested order

1 (version control) → 2 (parameter lifecycle) → 3 (verification) → 5 (state) →
6/7 (copy-paste, funnels) → 12 (definitions, also fixes §2 vocabulary) → 8/9/10/11 → 4 → 13/14.
Each new mutating tool should follow the existing patterns: phase tags,
size-bounded results, async request/poll/delete for NiFi request resources.
