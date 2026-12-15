# premonition: instructions for Claude

- `task check` must pass before every commit. `task format` applies the formatters first.
- One side only: `task backend:check` or `task frontend:check`.
- One test file: `uv run pytest --no-cov tests/test_db.py` in `backend/`, `pnpm exec vitest run src/home.test.tsx` in `frontend/`.
- The other checks are under [Checks](README.md#checks).

## API changes

- After changing API routes, request or response models, or anything else that affects OpenAPI, run `task api:generate` before adapting or checking frontend consumers.
- Never edit `frontend/openapi.json`, `frontend/src/client/`, `frontend/src/routeTree.gen.ts` or `.github/workflows/actions.lock` by hand. Run `task actions:lock` after changing any `uses:`.

## Production image

- Run `task image:check` before committing a change to the image, `compose.yaml`, migrations, dependencies, `frontend/vite.config.ts`, the packaged checks, or, in `backend/app/`, `backup.py`, `restore.py`, `frontend.py`, the health check or how the server starts.

## Branches and pull requests

- Never merge into `main` locally.
- After a pull request is merged, switch to `main` and fast-forward it to `origin/main`.
- No history in the tree: no comment, name or doc refers to earlier versions, removed files, specs, issues or pull requests.

## Review findings

- Fix a finding only if someone using this project would hit the problem in normal use, and keep the fix no bigger than the problem.
- Fix every occurrence of the same bug on the branch together.
