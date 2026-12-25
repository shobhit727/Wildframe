# ADR-0024: Viewing profiles inside one adult account

| Field | Value |
|---|---|
| Status | **Accepted** |
| Date | 2026-12-25 |
| Implementation | **Partly built**: stored profiles, their rules and the sign-up age rule. Profile tokens, title ratings and the web selector follow. |

## Context

[ADR-0013](0013-adult-accounts-with-teen-profiles.md) decided on adult account holders with adult and teen profiles. This record says how profiles are stored and guarded.

## Decision

- **Sign-up asks for a birth date** and refuses under 18. The date is used once and not stored; a refused address stays refused for a day.
- **user-service owns profiles.** At most five per account, held by a unique slot in the database so that parallel requests cannot exceed it.
- **The server decides every age.** A teen profile stores the birth year and month; `max_age` is computed on each read in UTC, the birth month counting as not yet passed. The account holder may set a lower limit.
- **One PIN per account**, not one per profile, so no adult profile is left open beside a teen one. It is required while a teen profile exists. It is stored as a bcrypt hash, attempts are counted before they are checked, and lockouts grow.
- A **fresh password sign-in** can stand in for the PIN, which is how a forgotten PIN is replaced.
- **Country rules are data** (`wildframe_compliance.launch_regions`), one entry per country. An unlisted or unknown country gets no teen profile. Which evidence opens 18+ titles is a setting there; where the set is empty (India, Germany) they stay hidden.
- From the date a country sets for an identity check, teen profiles without one count as locked. The check itself is not built.
- The **account holder may open any teen profile**. There is no separate history screen; the teen's first-use notice says this in one line.
- Every change that must end a profile's tokens raises its `token_version`.

## Rejected

- A separate account for a minor linked to an adult's: [ADR-0013](0013-adult-accounts-with-teen-profiles.md).
- A PIN per profile: an adult profile without one would be a way round.
- Storing a teen's full birth date or computed age.
- Counting profiles before inserting: two requests can both pass the count.

## Consequences

Until the gateway supplies the viewer's country, teen profiles cannot be created in production. A plan check needs billing-service; without an answer the request is refused.
