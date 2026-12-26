# ADR-0031: Launch before DRM; DRM is the first large item after launch

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-25 |
| Decided by | Repository owner |
| Implementation | **Decided, not built.** |

## Context

DRM needs vendor agreements and certificates ([DRM scope](../DRM_SCOPE.md)). Many
studios require it.

## Decision

- Launch does not wait for DRM.
- DRM is the first large item after launch and will not be dropped.
- Each title gets a "needs DRM" setting. A title with it cannot be released until
  DRM exists.

## Consequences

- Titles that require DRM stay unreleased at first.
- The setting is needed at launch, before DRM itself.
