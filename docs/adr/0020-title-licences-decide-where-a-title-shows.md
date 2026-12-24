# 0020. Title licences decide where and when a title shows

Status: accepted

## Context

Titles come from contracted studios and creators (ADR-0016), whose contracts name
territories and dates. This is narrower than the countries Wildframe is open in.

## Decision

- A title is available in a country while a licence for it, or a `GLOBAL` one,
  is running. No licence means not available.
- content-service holds the licences and answers. Lists filter in the database;
  search asks content-service about its hits; playback asks per title.
- One switch, `titleLicence.enforce`, off by default, with a report of the titles
  it would hide.
- A signed URL lives no longer than the licence.

## Why

- Default "not available": a missing record then cannot show a title outside its
  contract.
- Switch off by default: existing titles have no records yet and must not vanish
  without notice.
- Ask content-service instead of copying dates into the search index: a licence
  starts and ends without any event that would update the index.

## Consequences

- Search makes one more call, and returns an error rather than unchecked results
  if it fails. A page of results can hold fewer than asked for.
- Playback cannot start while content-service is unreachable.
- Recommendation lists hold ids only and are not filtered; the title page answers
  404 for an unavailable one.
