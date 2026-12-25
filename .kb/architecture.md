# Preface

What the charm deploys, how one reconcile turns Juju state into the Hindsight workload, and which module implements each concern. Read this before changing anything under `src/` or `charmcraft.yaml`.

IMPORTANT: Read the `.kb/agents.md` file.


# Laws

## §1 - Holistic reconcile

Every state-changing event runs the one `_reconcile` handler in `src/charm.py`, which derives the whole desired state and applies it. Do not add an event handler that changes the workload partially.

## §2 - Pure environment

`src/hindsight_env.py` turns config, secret content, relation data and proxy settings into service environments without touching the Juju model or the container. Keep it pure so it is unit tested without `ops`.

## §3 - Status from collect-status

Unit status is set only in `_on_collect_unit_status`. A reconcile that cannot proceed raises `StatusError`, stops the services and leaves the message for collect-status to report.

## §4 - No silent fallback to pg0

A unit that has served from the `database` relation never switches to the embedded database on its own. It blocks until the relation returns or the `use-embedded-database` action is run.

## §5 - Upstream image

The workload is the upstream `ghcr.io/vectorize-io/hindsight` image, pinned by `upstream-source` in `charmcraft.yaml`. `src/defaults.py` mirrors its container layout. Update both together when the image changes its paths, user or ports.


## §6 - Per-key access is checked inside Hindsight

While `bank-access` is set, Hindsight loads the extensions in `src/bank_access/` and asks them about every operation on a bank. Nothing in front of the API repeats the checks. Before changing the pinned image, check that its validator hooks still cover every bank route, as the integration tests do, and that `extension.py` still matches the hook signatures.

## §7 - One policy

The charm validates `bank-access` with `src/bank_access/policy.py`, the same module the extensions enforce. Do not parse or check the configuration a second way.

## §8 - Members are judged by their grants

Members and applications are checked by the same validator as client keys, from the request's `tenant_id`. A grantee's access is read and write on exactly the banks granted to it, less deleting a bank. Do not add a second way to decide a member's request.

## §9 - Grants in their own schema

Grants live in the `bank_access` schema of Hindsight's database. The extensions never write Hindsight's own tables, and the grants API creates a bank through Hindsight's engine, as the admin.


# Concepts

## Modules

- `src/charm.py`: the `CharmBase` subclass. Event wiring, `_desired_state`, `_reconcile`, pg0 volume preparation, the `use-embedded-database` action and status.
- `src/hindsight_env.py`: config, secret and relation data to environment variables for the API and Control Plane.
- `src/workload.py`: the Pebble layer. Two services, `hindsight-api` and `hindsight-control-plane`, and their checks.
- `src/defaults.py`: container paths, ports, service, check and relation names.
- `src/bank_access/`: per-key bank access, shipped in the charm and pushed into the workload container. `policy.py` is pure: configuration parsing, bank patterns and key identification. `extension.py` holds Hindsight's tenant and operation validator extensions. `members.py` verifies member and application tokens, `grants.py` keeps grants in PostgreSQL, and `grants_api.py` is the HTTP extension that serves the grants API.
- `lib/charms/`: vendored charm libraries, `data_platform_libs.v0.data_interfaces` and `traefik_k8s.v2.ingress`. Update them with `charmcraft fetch-libs`, never by hand.

## Workload

- The API listens on 8888 and the Control Plane on 9999. Both run as the `hindsight` user (UID 1000).
- The API's readiness check is an HTTP probe of `/health`. The Control Plane check is a TCP probe.
- The image bundles its embedding and reranker models and LiteLLM's price map. The charm sets `HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE` and `LITELLM_LOCAL_MODEL_COST_MAP` so startup makes no network calls.
- The model's `juju-http-proxy`, `juju-https-proxy` and `juju-no-proxy` reach the charm as `JUJU_CHARM_HTTP_PROXY` and so on, and the API as `HTTP_PROXY`, `HTTPS_PROXY` and `NO_PROXY` in both upper and lower case. Juju fires no hook when they change, so `update-status` compares the planned proxy with the current one and reconciles on a difference.

## Database modes

- Embedded: pg0 inside the API process, stored on the `data` storage volume at `/home/hindsight/.pg0`. Kubernetes mounts the volume root-owned, so the reconcile hands it to `hindsight` once. Only one unit may serve from pg0. With more planned units, a unit whose volume holds no data blocks.
- External: the `database` relation to `postgresql-k8s` with pgvector, or a `database-url` key in `env-secret` for a PostgreSQL that Juju does not manage. Units share memory through it.
- `allow-embedded-database=false` makes a unit without an external database block instead of starting pg0.

## Configuration and secrets

- `env-secret` names a Juju secret. Each key becomes an environment variable: `llm-api-key` becomes `HINDSIGHT_API_LLM_API_KEY`. `tenant-api-key` turns on the API-key tenant extension, and `hindsight-cp-access-key` protects the Control Plane.
- `extra-env` passes other non-secret Hindsight settings.
- `bank-access` maps client names to `banks` and `read-banks` patterns, and `access-keys` names a Juju secret mapping client names to their keys. Per-key access needs `tenant-api-key` as the admin key.
- `ann-iterative-scan=false` is for pgvector older than 0.8.0.

## Relations

- `database` (`postgresql_client`, limit 1, optional).
- `ingress` (`ingress`): the API only, with the path prefix stripped. The Control Plane cannot be served under a prefix.

## Per-key bank access

- Off (`bank-access` empty): a `tenant-api-key` turns on Hindsight's built-in `ApiKeyTenantExtension`, which accepts only the admin key.
- On: the charm pushes `src/bank_access/` to `/home/hindsight/.hindsight-extensions`, puts that directory on the API's `PYTHONPATH`, and names `bank_access.extension:BankAccessTenant` in `HINDSIGHT_API_TENANT_EXTENSION` and `bank_access.extension:BankAccessValidator` in `HINDSIGHT_API_OPERATION_VALIDATOR_EXTENSION`. Hindsight passes each extension the `HINDSIGHT_API_<SLOT>_*` settings with the prefix removed, so both get `API_KEY` (the admin key), `CLIENT_KEYS` and `BANK_ACCESS`. `HINDSIGHT_BANK_ACCESS_CODE` holds a digest of the extension's code, so a charm upgrade with new code restarts the API.
- The tenant extension compares the bearer token in constant time with the admin key and every client key, and sets the request's `tenant_id` to the client's name, or `admin`. Every caller uses Hindsight's one schema.
- The validator decides each hook from `tenant_id`. Hindsight's `validate_bank_read` and `validate_bank_write` name the operation with a read or a write enum, so new operations need no change. Requests marked `internal`, Hindsight's own background work, pass: their request was checked when it was made. A request with no recognized `tenant_id` is refused.
- Hindsight resolves aliases, a clone's or import's target bank, and a reflect's linked knowledge banks before calling the hooks, as the caller, so the validator always sees real bank ids.
- The admin key's bank list scope includes every bank. A client's list is filtered by its patterns, and Hindsight pages it afterwards.
- `filter_mcp_tools` only narrows what MCP offers, by the session's bank: the bank in `/mcp/<bank>/`, or `HINDSIGHT_MCP_BANK_ID` (`default`) on `/mcp/`. Each tool call reaches the same engine hooks as HTTP.

## Member bank access

- `member-issuer`, `member-audience` and the `grants-key` secret turn it on. The extensions are loaded while either `bank-access` or `member-issuer` is set, and `bank_access.grants_api:GrantsApi` is named in `HINDSIGHT_API_HTTP_EXTENSION`, which Hindsight mounts under `/ext/`.
- The tenant extension first compares the bearer value with the admin key, the grants key and every client key. Only a value that matches none, and has the three dot-separated parts of a JSON Web Token, is verified as a token. The grants key's `tenant_id` is refused by every validator hook.
- Tokens are verified with PyJWT from the image, against the keys at the `jwks_uri` of `<member-issuer>/.well-known/openid-configuration`, accepting only asymmetric algorithms. The keys are cached for ten minutes, and a token with a key ID the cache does not hold refetches them, at most once a minute. The issuer is reached through the model's proxy, as the LLM provider is.
- A token with no `email` that is not an application's is looked up at the issuer's `userinfo_endpoint` with the token itself. The answer must name the token's `sub`, and is held, keyed by the token's SHA-256, until the token expires.
- A member's `tenant_id` is `member:<email>` and an application's `app:<client id>`. Client names cannot contain `:`, so the marks never meet a client's name.
- Grants are one table, `bank_access.grants (bank_id, grantee, granted_at)`, created on startup if it is missing, on the connection pool of Hindsight's engine. The validator reads a caller's grants on every request, so a change applies at once on every unit.
