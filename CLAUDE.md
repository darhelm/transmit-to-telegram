# Working on this repo

## Commits

- Always use [Conventional Commits](https://www.conventionalcommits.org/): `type(scope): summary`
  - types: `feat`, `fix`, `perf`, `refactor`, `test`, `docs`, `build`, `ci`, `chore`
  - scope is optional and names the area, e.g. `upload`, `jobs`, `db`, `docker`, `make`
  - summary: imperative, lowercase, no trailing period, ≤ 72 characters
  - body (optional): what changed and why, wrapped at 72 columns
  - breaking changes: `type!:` and a `BREAKING CHANGE:` footer
- Never add `Co-Authored-By` trailers or "Generated with Claude Code" lines.
- One logical change per commit where practical.

## Checks before committing

- `ruff check src tests` and `pytest` must pass (`make test` runs both in Docker).
