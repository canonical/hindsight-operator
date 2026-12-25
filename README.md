# Hindsight Operator

## Description

The Hindsight Operator deploys and operates [Hindsight](https://github.com/vectorize-io/hindsight), Vectorize's agent-memory server, on Kubernetes.

This operator provides:
- The Hindsight API (port 8888) and Control Plane web UI (port 9999)
- An embedded PostgreSQL for single-unit deployments
- An external PostgreSQL with pgvector, for scaling out with shared memory
- LLM provider configuration, with keys held in a Juju secret
- Optional API-key authentication
- Ingress for the API

It is the Kubernetes counterpart of the [Hindsight Workshop SDK](https://github.com/mz2/hindsight-sdk) and uses the upstream `ghcr.io/vectorize-io/hindsight` image.

## Usage

Bootstrap a Kubernetes controller to Juju (Juju 3.3+) and create a model:

```shell
juju add-model hindsight
```

To deploy a single unit with the embedded database:

```shell
juju deploy hindsight --channel latest/edge --storage data=1G
```

The embedded database lives on the `data` storage volume and supports one unit. Without `--storage data=1G` the charm blocks rather than keep memories on the container's own filesystem, which a pod restart would wipe. Data is not migrated between the embedded and an external database.

### LLM provider

By default `llm-provider=none`: retain and recall work, but reflection does not. To use a provider, put its key in a Juju secret:

```shell
juju add-secret hindsight-keys llm-api-key=sk-...
juju grant-secret hindsight-keys hindsight
juju config hindsight llm-provider=openai llm-model=gpt-4o-mini \
  env-secret=secret:<id>
```

If the model has a proxy (`juju-https-proxy`), the charm passes it to Hindsight, and the proxy must allow your provider's host. Nothing else needs internet access: the charm runs Hindsight's bundled models offline. To use a different local model, set `HF_HUB_OFFLINE=0` in `extra-env`, and allow `huggingface.co` if proxied. Secret keys become Hindsight environment variables: `llm-api-key` becomes `HINDSIGHT_API_LLM_API_KEY`, and so on. Setting `tenant-api-key` turns on API-key authentication, and `hindsight-cp-access-key` protects the Control Plane. Use `extra-env` for any other non-secret setting.

### Upgrading

The charm runs Hindsight 1.4.1. When a new charm revision brings a newer Hindsight, Hindsight migrates its database on its first start, and the migrations cannot be undone. Back up the database before refreshing: with an external PostgreSQL, use the PostgreSQL charm's `create-backup` action, and with the embedded database, copy the `data` volume. The first start after a large upgrade takes longer while Hindsight rewrites its biggest tables.

Hindsight 1.4.1 turns on knowledge banks and sessions by default. A knowledge bank that embeds with the bundled local model needs about 4 GB more memory. Set `HINDSIGHT_API_ENABLE_KB=false` or `HINDSIGHT_API_ENABLE_SESSIONS=false` in `extra-env` to turn either off.

## Relations / Integrations

### Database

To scale beyond one unit, relate to PostgreSQL. Hindsight keeps everything there, so it needs no `data` storage: deploy it without `--storage`. Hindsight needs pgvector, which must be enabled on the PostgreSQL charm:

```shell
juju deploy postgresql-k8s --channel 14/stable --trust \
  --config plugin_vector_enable=true    # 16 track: plugin-vector-enable=true
juju deploy hindsight --channel latest/edge --config allow-embedded-database=false
juju integrate hindsight postgresql-k8s
juju add-unit hindsight -n 2
```

Hindsight also uses the `btree_gin` extension when it can create it, to index tags: enable it too (`plugin_btree_gin_enable=true`, or `plugin-btree-gin-enable=true` on the 16 track). Without it, Hindsight skips those indexes.

With pgvector older than 0.8.0, also set `ann-iterative-scan=false`. Hindsight otherwise logs a warning and drops the setting, and filtered searches can return fewer results either way.

For a PostgreSQL that Juju doesn't manage, set `database-url=postgresql://...` in `env-secret` instead.

If the relation is later removed, the charm blocks rather than switching to an empty embedded database. Relate again, or run `juju run hindsight/0 use-embedded-database` to start over on the embedded database.

### Ingress

To expose the API, for example through Traefik:

```shell
juju integrate hindsight:ingress traefik-k8s
```

The Control Plane web UI (port 9999) cannot be served under a path prefix, so it gets its own hostname through the separate `control-plane-ingress` endpoint, for example with `ingress-configurator` in front of an HAProxy ingress:

```shell
juju deploy ingress-configurator hindsight-ui-ingress --trust --config hostname=<ui-hostname>
juju integrate hindsight-ui-ingress:haproxy-route <haproxy-app-or-offer>
juju integrate hindsight:control-plane-ingress hindsight-ui-ingress:ingress
```

While this relation exists, the Control Plane runs only with `hindsight-cp-access-key` set in `env-secret`. Without it the charm stops the UI and withdraws the route, so it is never reachable without a login.

Without an ingress, reach the UI with `kubectl port-forward svc/hindsight 9999 -n <model>`.

## Per-key bank access

Give each client application its own API key, limited to the memory banks it may use. `banks` are read and write, `read-banks` are read only, and names may be shell-style patterns:

```shell
juju add-secret hindsight-access-keys \
  medic-agent=$(openssl rand -hex 32) auditor=$(openssl rand -hex 32)
juju grant-secret hindsight-access-keys hindsight
juju config hindsight access-keys=secret:<id> bank-access='
medic-agent:
  banks: [medic-*]
  read-banks: [shared]
auditor:
  read-banks: ["*"]
'
```

Clients send their key as `Authorization: Bearer <key>`. A key then:

- lists, recalls from, reflects on and searches only the banks it may read
- stores in, changes, deletes and creates only banks matching its `banks`
- is offered on `/mcp/<bank>/` only the MCP tools its access to that bank allows. The multi-bank `/mcp/` uses Hindsight's default bank, so a client that cannot read it is offered nothing there
- is held to the same patterns for knowledge banks, sessions, aliases, clones, and MCP tools that name their bank

Hindsight itself checks every operation on a bank: the charm loads its own tenant and operation validator extensions into the API. Each refusal is logged with the client's name, never its key. The admin key (`tenant-api-key` in `env-secret`, required) keeps full access, and the Control Plane uses it. All banks stay in one database schema. Hindsight serves `/metrics` without authentication either way.

An invalid `bank-access`, a client without a key, or a missing admin key blocks the unit with a message. Clear `bank-access` to turn the feature off: the API then accepts only the admin key.

## Member bank access

Let people reach the banks granted to their email, and your teams' applications the banks granted to their client ID, with tokens from your identity provider. A provisioning system, such as the agent provisioner, grants and withdraws the banks. Put the key it uses in a secret, and name your OpenID Connect issuer and the audience its tokens are issued for:

```shell
juju add-secret hindsight-grants-key key=$(openssl rand -hex 32)
juju grant-secret hindsight-grants-key hindsight
juju config hindsight grants-key=secret:<id> \
  member-issuer=https://identity.example.com \
  member-audience=hindsight
```

Member access needs the admin key (`tenant-api-key` in `env-secret`), as per-key access does, and works alongside it.

A member or an application sends its token as `Authorization: Bearer <token>`. Hindsight checks the token's signature against the issuer's published keys, and its issuer, audience and expiry. A token with a verified `email` claim is a member's. A token with no email, whose `client_id` is its `sub`, is an application's, as the `client_credentials` grant issues. Either one then:

- lists, recalls from, reflects on, stores in and changes only the banks granted to it
- is offered on `/mcp/<bank>/` the bank's MCP tools, on a granted bank only
- cannot delete a bank, or create one that is not granted to it

The provisioning system sends the grants key as `Authorization: Bearer <key>` to the grants API, which Hindsight serves under `/ext/`. The key reaches nothing else, so it cannot read memories. A grantee is an email or a client ID:

| Request | Effect |
|---|---|
| `PUT /ext/admin/banks/<bank>` | creates the bank if it does not exist |
| `GET /ext/admin/banks/<bank>/grants` | lists the bank's grantees, as `{"grants": [...]}`, or 404 if there is no such bank |
| `PUT /ext/admin/banks/<bank>/grants/<grantee>` | grants the bank, or 404 if there is no such bank |
| `DELETE /ext/admin/banks/<bank>/grants/<grantee>` | withdraws the grant, or 404 if there is none |

The agent provisioner reaches it with `HINDSIGHT_URL` set to `https://<hindsight>/ext`. A grant applies to the grantee's next request on every unit. Grants are kept in Hindsight's database, in a schema of their own, so they are shared by every unit and kept when member access is turned off. Clear `member-issuer` to turn member access off.

## Security

Without `tenant-api-key`, the API accepts unauthenticated requests from anything that can reach it. Set a tenant key before exposing the API.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to build and test the charm.

## License

The Hindsight Operator is free software, distributed under the Apache Software License, version 2.0. See [LICENSE](LICENSE) for more information. Hindsight itself is Apache-2.0 licensed by Vectorize.
