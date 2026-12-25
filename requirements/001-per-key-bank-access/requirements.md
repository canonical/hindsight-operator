# Requirements: Per-key bank access

## Why

One Hindsight deployment often serves several client applications, such as agents. With a single API key, every client can read, change and delete every other client's memories. Operators need a key per client, limited to that client's memory banks, without separate database schemas or changes to the managed PostgreSQL.

## Stories

- **US-1 (P1)**: An operator running Hindsight for several client applications needs each client limited to its own banks, so one client cannot read, change or discover another's memories. Motivates FR-001, FR-003, FR-004, FR-005, FR-007, FR-008, FR-016, FR-018, FR-019.
- **US-2 (P1)**: An operator needs keys that read some banks without changing them, so an auditor or a shared handbook can be read safely. Motivates FR-004, FR-005, FR-006.
- **US-3 (P1)**: An operator needs the admin key and the Control Plane to keep full access to every bank, so the deployment can still be managed. Motivates FR-002, FR-011.
- **US-4 (P2)**: An agent that uses MCP needs the same limits there, so MCP does not undo the isolation. Motivates FR-010.
- **US-5 (P2)**: An operator needs a clear message for a wrong configuration and a way to turn the feature off, so a mistake never leaves the deployment more open than intended. Motivates FR-012, FR-013, FR-014, FR-017.
- **US-6 (P3)**: A reviewer needs the feature demonstrated against a live deployment as readable steps, so the behavior can be checked and rerun. Motivates SC-006.

## Requirements

- **FR-001**: WHERE per-key access is configured, THE SYSTEM SHALL accept requests authenticated with the admin key or a configured client key, and refuse every other request to a non-public route as unauthenticated.
- **FR-002**: WHERE per-key access is configured, THE SYSTEM SHALL give the admin key full access to every bank and every operation.
- **FR-003**: WHEN a client key lists memory banks or knowledge banks, THE SYSTEM SHALL return only the banks the key may read, with the total and paging computed over those banks.
- **FR-004**: WHEN a client key reads from, recalls from, reflects on or searches a bank, including its documents, mental models and sessions, THE SYSTEM SHALL allow it only if the bank matches the key's read-write or read-only patterns.
- **FR-005**: WHEN a client key writes to, changes, deletes or creates a bank, including its memories, configuration, mission, disposition and sessions, THE SYSTEM SHALL allow it only if the bank matches the key's read-write patterns.
- **FR-006**: IF a client key's request is refused because the bank is read-only for that key, THEN THE SYSTEM SHALL say so in the response.
- **FR-007**: WHEN a client key's request reaches more than one bank, as a clone, an import into a named bank, an MCP tool that names its bank, or a reflect that also reads linked knowledge banks does, THE SYSTEM SHALL apply the key's access to each bank it reaches.
- **FR-008**: WHEN a client key requests an operation on a bank that Hindsight names as a read or a write, THE SYSTEM SHALL decide it by FR-004 and FR-005, also for an operation that a later Hindsight release adds.
- **FR-009**: Withdrawn. Hindsight resolves bank identifiers and aliases before the access checks, which see the real bank (FR-018).
- **FR-010**: WHEN a client key uses MCP, THE SYSTEM SHALL offer only the tools the key's access to the session's bank allows, read tools on a read-only bank and none on a bank it cannot read, and SHALL check every tool call by FR-004, FR-005 and FR-007. The session's bank is the one in `/mcp/<bank>/`, and Hindsight's default bank on `/mcp/`.
- **FR-011**: WHERE per-key access is configured, THE SYSTEM SHALL keep the Control Plane working with the admin key's view of every bank.
- **FR-012**: THE SYSTEM SHALL read client keys from a Juju secret named by the `access-keys` option, and each client's read-write and read-only bank patterns from the `bank-access` option.
- **FR-013**: IF `bank-access` is invalid, names a client without a key or a client called `admin`, gives two clients the same key, gives a client the admin key, or no admin key is set, THEN THE SYSTEM SHALL block the unit with a message naming the problem and serve no API.
- **FR-014**: WHEN `bank-access` is cleared, THE SYSTEM SHALL accept only the admin key.
- **FR-015**: THE SYSTEM SHALL keep every bank in Hindsight's existing database and schema, and require no change to the PostgreSQL deployment.
- **FR-016**: WHERE per-key access is configured, THE SYSTEM SHALL check client keys inside Hindsight, so that neither the HTTP API nor MCP reaches a bank without the checks.
- **FR-017**: WHEN THE SYSTEM refuses a client key's request, THE SYSTEM SHALL log the client's name and the reason, and no key.
- **FR-018**: WHEN a client key reaches a bank through an alias, THE SYSTEM SHALL check the bank the alias names.
- **FR-019**: THE SYSTEM SHALL apply a client's patterns to knowledge banks as it does to memory banks, which share their names.

## Key Entities

- **Client**: an application with a name, one API key, read-write bank patterns and read-only bank patterns.
- **Admin key**: the existing `tenant-api-key`, with full access.
- **Bank pattern**: an exact bank name or a shell-style pattern, matched case-sensitively against the whole bank name. It applies to memory banks and knowledge banks.

## Success Criteria

- **SC-001**: 0 refused cross-tenant requests (reads, recalls, writes, deletes, exports) return another client's memories, across the unit, integration and spread suites.
- **SC-002**: Each client key lists exactly the banks its patterns allow in 100% of the listing checks of the test suites.
- **SC-003**: Read-only keys succeed on 100% of read checks and are refused on 100% of write, create and delete checks.
- **SC-004**: An operator adds a client with its banks in 3 Juju commands or fewer.
- **SC-005**: A change to `bank-access` or `access-keys` takes effect within 5 minutes, without redeploying.
- **SC-006**: A spread suite demonstrates stories 1 to 4 in 6 or more separately reported tasks, and runs in CI.

## Edge Cases

- Bank patterns match the whole name, case-sensitively: `a-*` matches neither `A-notes` nor `xa-notes`.
- A client key that matches no pattern authenticates, lists no banks and is refused on every bank.
- A client that creates a bank matching its read-write patterns sees it, and other clients do not.
- A client may name an alias of its own bank after another client's bank that does not exist yet. The other client's requests to that name then reach the first client's bank and are refused, and none of its data is shown.
- A client may link another client's knowledge bank to its own memory bank. Reflect then skips the linked knowledge bank, because the client cannot read it.
- Hindsight's own background work for a request, such as consolidation after a retain, runs without a client key and is not refused: the request was checked when it was made.
- A key in `access-keys` with no entry in `bank-access` is ignored.

## Assumptions

- The charm runs Hindsight 1.4.1 or later, whose engine calls its operation validator hooks for every operation on a bank, on HTTP and MCP alike.
- An operation Hindsight adds later reaches the checks only if Hindsight calls a validator hook for it. Hindsight tests that every bank route does, and the charm's integration tests check the routes of the pinned version.
- Clients send their key as `Authorization: Bearer <key>`, as they do for the admin key.
- Reflect reads memories and stores nothing in the bank. It spends LLM tokens on the operator's provider key.
- The Control Plane is an admin tool and keeps seeing every bank.
- Hindsight serves `/metrics` without authentication, with or without per-key access.

## Out of Scope

- Isolation in separate PostgreSQL schemas per key, as Hindsight's schema-per-tenant extensions offer. It would need the charm to create schemas in the managed database.
- Restricting the Control Plane per client. It would need per-user sign-in in the Control Plane.
- Restricting a client to some tags within a bank, which Hindsight's tag scopes allow.
- Refusal counts as metrics. They would need a metrics endpoint and the COS relations.
