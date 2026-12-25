# ADR-0030: Studios, members and roles

Status: Accepted (owner decision, 2026-12-25)

This extends [ADR-0017](0017-contracted-creators-only.md).

## Context

The contract party is usually a company in which several people do different
work, and one person may work for several.

## Decision

- creators-service owns studios, members, title grants, invitations and a studio
  log that is only added to. A professional working alone is a studio of one.
- One invitation by Wildframe staff creates the studio and its first owner. The
  studio takes the owner's user id, so existing creator accounts and titles map
  to a studio without a lookup table. Suspending or ending the creator does the
  same to that studio.
- Five roles: owner, publisher, uploader, analyst, finance. Publisher exists so
  that releasing does not require being an owner. A studio always keeps an owner.
- Release and bank details are decided by the studio's own roles. A studio may
  switch on a second approval for itself. There are no waiting times.
- Other services ask `GET /internal/studio-access` with the caller's own token,
  as uploads-service already asks about creators. No answer means no.
- The invitation token goes back to the inviting owner and is not sent by the
  platform, so it never passes through a queue or a mail log. It is usable only
  from the invited, confirmed address.
- `content.studio_id` records a title's studio. content-service has its own
  database, so existing titles stay empty.

## Consequences

The access check serves requests made by a signed-in person; a background job
with no user token cannot use it. Stronger sign-in for members is added in
`app/api/studio_auth.py`.
