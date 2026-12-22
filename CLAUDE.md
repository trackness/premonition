# premonition: instructions for Claude

- Read files with Read and change them with Edit or Write. The shell is for git, searching, tests, formatters and the project's own tasks and scripts.
- Before each commit, run the tests of what it changes; do not rely on a hook for it. `task check` must pass before a branch is pushed. `task format` applies the formatters.
- One side only: `task backend:check` or `task frontend:check`.
- One test file: `uv run pytest --no-cov tests/test_db.py` in `backend/`, `pnpm exec vitest run src/home.test.tsx` in `frontend/`.
- The other checks are under [Checks](README.md#checks).

## API changes

- After changing API routes, request or response models, or anything else that affects OpenAPI, run `task api:generate`, commit what it writes together with the change, and only then adapt or check frontend consumers. Without it `task check` fails on that commit.
- Never edit `frontend/openapi.json`, `frontend/src/client/`, `frontend/src/routeTree.gen.ts` or `.github/workflows/actions.lock` by hand. Run `task actions:lock` after changing any `uses:`.

## Production image

- Run `task image:check` before opening a pull request that changes the image, `compose.yaml`, migrations, dependencies, `frontend/vite.config.ts`, the packaged checks, or, in `backend/app/`, `backup.py`, `restore.py`, `frontend.py`, the health check or how the server starts.

## Branches and pull requests

- Never push to `main` or merge into it locally. GitHub does not stop you: the ruleset lets a repository admin's push through.
- Commits follow Conventional Commits 1.0.0, and branches follow Conventional Branch 1.0.0 (lowercase `a-z`, `0-9` and single hyphens).
- After a pull request is merged, switch to `main` and fast-forward it to `origin/main`.
- No history in the tree: no comment, name or doc refers to earlier versions, removed files, specs, issues or pull requests.

## Libraries

- Before using a library's API, read its installed source in `.venv` or `node_modules`, or its current documentation.
- Add packages with unpinned lower bounds, for Dependabot: `uv add` with `>=`, `pnpm add` with `^`. Keep the pins that exist, such as `@hey-api/openapi-ts`.
