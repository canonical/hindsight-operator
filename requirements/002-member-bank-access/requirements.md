# Requirements: Member bank access

## Why

A company deployment of Hindsight serves people and the applications their teams run, not only client applications with a key configured on the charm. A person should reach the banks they were given with their own company identity, and a team's application with a credential from the same identity provider, so nobody hands out or rotates a key on the charm for either. A provisioning system outside the charm, such as the agent provisioner, decides who may use which bank. It needs an API to create banks and to grant and withdraw them, without being able to read anyone's memories.

## Stories

- **US-1 (P1)**: A member of a team needs to store and recall memories in the banks granted to their email by signing in as themselves, so nobody holds a key on their behalf. Motivates FR-001, FR-002, FR-003, FR-004, FR-005.
- **US-2 (P1)**: A provisioning system needs to create a bank and grant it to people by email and to applications by client ID, and withdraw that access, so access follows team membership without an operator. Motivates FR-007, FR-008, FR-009, FR-010.
- **US-3 (P1)**: An operator needs a member or an application to be unable to reach any bank that was not granted to it, so a shared deployment keeps each team's memories apart. Motivates FR-003, FR-004, FR-011, FR-018, FR-019.
- **US-4 (P2)**: An operator needs to turn member access on and off with configuration, and see a clear message for a wrong configuration, so a mistake never leaves the deployment more open than intended. Motivates FR-012, FR-013, FR-014, FR-015, FR-016.
- **US-5 (P1)**: A team's application, such as a service the team runs, needs to reach the team's banks with a credential the provisioning system gave it, so no key is configured on the charm for it. Motivates FR-001, FR-002, FR-003, FR-017.

## Requirements

- **FR-001**: WHERE member access is configured, THE SYSTEM SHALL accept any request whose bearer token is a JSON Web Token signed with a key the configured issuer publishes, issued by that issuer, for the configured audience, and not expired. It SHALL take a member's identity from the token's `email` claim, or, for a token without one, from the email the issuer's userinfo endpoint returns for it, compared without regard to case.
- **FR-002**: IF a token's `email_verified` claim is false, or neither the token nor the issuer's userinfo for it gives an email and the token has no `client_id` claim equal to its `sub` claim, THEN THE SYSTEM SHALL refuse the request as unauthenticated.
- **FR-003**: WHEN a member or an application reads from, recalls from, reflects on, stores in or changes a bank, including its memories, documents, mental models, sessions, configuration, mission and disposition, THE SYSTEM SHALL allow it only if the bank is granted to the member's email or the application's client ID.
- **FR-004**: WHEN a member or an application deletes a bank, or uses or creates a bank not granted to it, THE SYSTEM SHALL refuse it. WHEN its request reaches more than one bank, as 001 FR-007 lists, THE SYSTEM SHALL apply its grants to each bank the request reaches.
- **FR-005**: WHEN a member or an application lists memory banks or knowledge banks, THE SYSTEM SHALL return only the banks granted to it, with the total and paging computed over those banks.
- **FR-006**: WHEN a member or an application uses MCP, THE SYSTEM SHALL offer the session's bank's tools only if that bank is granted to it, and SHALL check every tool call by FR-003 and FR-004. The session's bank is as in 001 FR-010.
- **FR-007**: THE SYSTEM SHALL offer a grants API, authenticated by the grants key or the admin key, with these operations, where a grantee is an email or an application's client ID:
  - `PUT /ext/admin/banks/{bank}`: create the bank if it does not exist
  - `GET /ext/admin/banks/{bank}/grants`: list the grantees the bank is granted to, as `{"grants": [...]}`, or 404 if the bank does not exist
  - `PUT /ext/admin/banks/{bank}/grants/{grantee}`: grant the bank to the grantee, or 404 if the bank does not exist
  - `DELETE /ext/admin/banks/{bank}/grants/{grantee}`: withdraw the grant, or 404 if there is none
- **FR-008**: THE SYSTEM SHALL make each grants API operation idempotent: repeating a create or a grant changes nothing and succeeds.
- **FR-009**: THE SYSTEM SHALL let the grants key reach the grants API and nothing else.
- **FR-010**: WHEN a grant is given or withdrawn, THE SYSTEM SHALL apply it to the grantee's next request on every unit.
- **FR-011**: THE SYSTEM SHALL keep grants in Hindsight's database, outside the schema Hindsight keeps banks in, so they are shared by every unit and kept across restarts, and SHALL require no change to the PostgreSQL deployment.
- **FR-012**: THE SYSTEM SHALL read the issuer and audience from the `member-issuer` and `member-audience` options, and the grants key from a Juju secret named by the `grants-key` option.
- **FR-013**: IF `member-issuer` is set and `member-audience` is not, the issuer is not an `https` URL, no admin key is set, or the grants key is missing or equal to the admin key or a client key, THEN THE SYSTEM SHALL block the unit with a message naming the problem and serve no API.
- **FR-014**: WHEN `member-issuer` is cleared, THE SYSTEM SHALL refuse every token and the grants API, and SHALL keep the grants for when member access is turned on again.
- **FR-015**: IF the issuer's keys cannot be fetched, THEN THE SYSTEM SHALL refuse token requests with a service-unavailable status, and SHALL keep serving the admin key and client keys.
- **FR-016**: WHEN THE SYSTEM refuses a member's or an application's request, THE SYSTEM SHALL log the email or client ID and the reason, and no token.
- **FR-017**: WHEN a token has no `email` claim and its `client_id` claim equals its `sub` claim, THE SYSTEM SHALL identify the caller as the application with that client ID, compared case-sensitively.
- **FR-018**: WHERE member access is configured, THE SYSTEM SHALL check tokens and grants inside Hindsight, so that neither the HTTP API nor MCP reaches a bank without the checks, and SHALL serve the grants API from Hindsight itself.
- **FR-019**: WHEN a member or an application reaches a bank through an alias, THE SYSTEM SHALL check the bank the alias names.

## Key Entities

- **Member**: a person identified by the verified email of a token from the configured issuer, from the token or the issuer's userinfo.
- **Application**: a client of the identity provider, identified by the `client_id` of a token it obtained for itself, with no email.
- **Grant**: a bank and a grantee, an email or a client ID, given access to it, with the time it was given.
- **Grants key**: a key that reaches only the grants API, held by the provisioning system.

## Success Criteria

- **SC-001**: 0 refused member or application requests return memories from a bank not granted to the caller, in the unit and integration suites.
- **SC-002**: Each member and application lists exactly the banks granted to it in 100% of the listing checks of the test suites.
- **SC-003**: A grant or a withdrawal changes the grantee's next request in 100% of the checks, on every unit of a multi-unit deployment.
- **SC-004**: The grants key is refused on 100% of the checks of routes outside the grants API.

## Edge Cases

- Emails are compared without regard to case, and the grants API reports them in lowercase. Client IDs are compared and reported as given.
- A grantee path segment with an `@` is an email and must be a single address, or it is refused with 400.
- A member or an application with no grants authenticates, lists no banks and is refused on every bank.
- An expired token, a token from another issuer, a token for another audience and a token signed with an unknown key are each refused as unauthenticated.
- A token signed with a key the issuer added after Hindsight last fetched its keys is accepted once Hindsight fetches them again.
- A bearer value that equals the admin key, a client key or the grants key is identified as that key before it is read as a token.
- A grant to a bank that the admin key later deletes stays until it is withdrawn, and applies again if the bank is created again.
- Hindsight's own background work for a request runs without the caller's token and is not refused, as in 001.

## Assumptions

- The charm runs Hindsight 1.4.1 or later, whose HTTP extension serves an extension's routes under `/ext/`, and whose operation validator hooks see every operation on a bank, as 001 assumes.
- The company identity provider publishes OpenID Connect discovery at `<issuer>/.well-known/openid-configuration`, with a `jwks_uri` and a `userinfo_endpoint`, issues its access tokens as JSON Web Tokens signed with an asymmetric algorithm, and may leave a person's email out of them.
- Members and applications get their tokens from the same issuer. An application gets its token with the `client_credentials` grant, for the configured audience, and its `sub` and `client_id` claims are its client ID.
- Members and applications send their token as `Authorization: Bearer <token>`, as client keys are sent, and obtain a new one before it expires.
- The `database` relation's user may create a schema in the database it is given, and the embedded database's user is its owner.
- The provisioning system sends its grants API calls under `/ext/`.

## Out of Scope

- Read-only grants. They would need a permission on each grant and the provisioning system to send it.
- Grants to groups of people. They would need the identity provider's group claims and a way to name a group in a grant.
- A member or application token in the spread suite. It would need a test identity provider served over https with a certificate the workload trusts, deployed beside the charm.
- Signing in to the Control Plane as a member. It would need per-user sign-in in the Control Plane.
