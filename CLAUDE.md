# SPA React Python: instructions for Claude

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
<!-- >>> template -->

## Template maintenance

This repository is also the template: `task init` makes a new application from it (for what it removes, see [How the template is laid out](README.md#how-the-template-is-laid-out)), and everything in a marked block is template-only.

- Run `task template:test` after any change, and `task template:verify` after a change to the application. Run `task template:verify:image` too for a change that affects the image, `compose.yaml` or the packaged checks. [Template tasks](README.md#template-tasks) describes each, and template CI runs exactly these.
- After changing the `init` tasks' variables or preconditions, run `task init` once at a terminal with a fake `gh` first on `PATH`: the tests do not cover the prompts.
- The application's files carry the identity `ghcr.io/trackness/spa-react-python`, `SPA React Python` and `spa-react-python`, which init replaces. Write those only for that identity, and write `trackness/spa-react-python` where a reference to the template itself must survive init.
- Marker syntax: [How the template is laid out](README.md#how-the-template-is-laid-out). Prose that mentions the marker syntax must not itself form a whole marker line.
<!-- <<< template -->
