<!-- BEGIN:nextjs-agent-rules -->

## This is NOT the Next.js you know

This version has breaking changes — APIs, conventions, and file structure may all differ from your training data. Read the relevant guide in `node_modules/next/dist/docs/` (resolved from this file's directory; in monorepos the `next` package may not be visible from the repo root) before writing any code. Heed deprecation notices.

This block is written and re-added by `next dev` — verify at `node_modules/next/dist/server/lib/generate-agent-files.js`. Removing it from a diff only re-creates the uncommitted change; committing it with your work keeps the tree clean.

<!-- END:nextjs-agent-rules -->

## This app

- In this install (Next.js 16.4.5) `node_modules/next/dist/docs/` does not exist:
  check behaviour against the installed source in `node_modules/next/dist/`.
- Install with `npm ci --legacy-peer-deps`. Check with `npm run lint`,
  `npm run type-check`, `npm test -- --run` and `npm run build`; end-to-end tests
  are `npx playwright test` and mock the API.
- Rules for server and client code, design tokens and content are in section 15
  of [`../../AGENTS.md`](../../AGENTS.md).
