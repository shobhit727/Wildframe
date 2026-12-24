# ADR-0018: How an upload becomes a playable title

| Field | Value |
|---|---|
| Status | **Proposed** |
| Date | 2026-12-24 |
| Implementation | media-pipeline, uploads-service, content-service, streaming-service |

## Context

An uploaded file has to be processed, stored, registered for playback and only
then offered for publishing. Encoding a film takes hours.

## Decision

- An upload names its title (and episode). `content.uploaded` carries them.
- media-pipeline's Kafka handler only writes a job row; a worker in the same
  service runs it, renewing the job lease during long stages.
- The pipeline asks content-service whether that creator may attach media to
  that title, stores the HLS output in S3, registers the master playlist with
  streaming-service and then marks the title ready.
- Those calls use `/api/v1/internal/...` routes with one shared key per
  receiving service (`X-Internal-Token`). The gateway does not forward them.
- content-service refuses to publish a title with no ready media. A later
  failed upload does not take away media that is already ready.
- Publishing stays an administrator's action; the pipeline never publishes.

## Rejected

- Encoding inside the Kafka handler: the consumer would be dropped from its
  group long before a film finishes.
- Events instead of calls for registration: the pipeline would not know whether
  the title is playable, and failures would surface in another service.
- Service JWTs: no service identity issuer exists yet.

## Consequences

Each receiving service needs `INTERNAL_API_TOKEN`; media-pipeline needs both
keys and S3 access. One worker per replica processes one job at a time.
