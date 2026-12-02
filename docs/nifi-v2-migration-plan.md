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
