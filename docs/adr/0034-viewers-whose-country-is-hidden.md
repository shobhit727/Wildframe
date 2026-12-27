# 0034. Viewers whose country is hidden

Status: accepted (partly built)

Date: 26 December 2026

## Context

Studios license titles per country. Tor, VPNs and similar tools hide which
country a viewer is in. [ADR-0019](0019-country-gate-closed-by-default.md)
refuses a request whose country is unknown, except for account routes.

## Decision

The owner was asked what somebody may watch when we cannot know their country,
and answered: "Use the card's country". The question already stated that signing
in, browsing and managing the account would work for everybody in any case.

- A paying viewer whose country is hidden gets the titles licensed in the
  country of their payment card.

Added by the lead agent, the owner can change it: without a card on file, only
titles licensed worldwide.

## Rejected

- Titles licensed worldwide only (recommended by the lead agent).
- No films at all for such viewers.

## Consequences

- Studio contracts must allow it (`oner-task.md`, item 23).
- The card's country must be one of the countries we serve.
- No card on file means worldwide titles only.
- A card's country says where the card was issued, not where the viewer is.
- Billing has to keep the card's country, and the country gate, title licences
  (#1398) and playback (#1403) have to use it.
- How a hidden country is recognised is not decided yet.
- **Partly built.** Billing keeps the card's country and playback uses it when a
  request has no country. The country gate still works as ADR-0019 describes, so
  such a request does not reach playback yet, and nothing marks a Tor or VPN
  address. That work is in [`PLAN.md`](../../PLAN.md).
