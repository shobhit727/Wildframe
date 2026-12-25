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
  streaming-service (one record per job, never rewritten) and then records the
  processed version with content-service.
- A new or replaced file is not playable until an administrator approves that
  version. Until then the last approved version stays live. Versions are ordered
  by upload time, so a slow older job cannot replace a newer one.
- Those calls use `/api/v1/internal/...` routes with one shared key per
  receiving service (`X-Internal-Token`). The gateway does not forward them.
- content-service refuses to publish a title with no approved version.
- The media tools open only MP4, MOV, MKV and WebM files, named to them
  explicitly, over the local-file protocol, without the service's environment,
  within limits on time, memory and output size.
- Publishing stays an administrator's action; the pipeline never publishes.

## Rejected

- Encoding inside the Kafka handler: the consumer would be dropped from its
  group long before a film finishes.
- Events instead of calls for registration: the pipeline would not know whether
  the title is playable, and failures would surface in another service.
- Service JWTs: no service identity issuer exists yet.

## Consequences

Each receiving service needs `INTERNAL_API_TOKEN`; media-pipeline needs both
keys, S3 access and a ClamAV daemon. A replica encodes
`PIPELINE_ENCODES_PER_POD` films at once, within its CPU limit, in one process.
The time limit of a job grows with the film's length and frame size. ClamAV
cannot scan a file above about 2 GB (`StreamMaxLength`, `MaxFileSize`); set
`AlertExceedsMax yes` so that it refuses rather than passes such a file.

Not covered here: running each encode as its own Kubernetes job, and separate
buckets per trust level.
