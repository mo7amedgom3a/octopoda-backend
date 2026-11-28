# Scripts

Small operational/developer scripts. They are **not** a second application layer; keep them
thin, driven by settings, and safe to run locally.

| Script | Purpose | Status |
| --- | --- | --- |
| `export_openapi.py` | Write the FastAPI OpenAPI schema to JSON for frontend codegen | implemented |
| `catalog_schema.py` | Fetch + trim the pinned Terraform provider schema (network) | implemented |
| `catalog_generate.py` | Parse provider docs into defaults/enums snapshots; validate schemas | implemented |
| `seed_catalog.py` | Validate + upsert `catalog.*` from the definitions (idempotent) | implemented |
| `catalog_icons.py` | Suggest `catalog.icons` keys for a kind (curation helper) | implemented |
| *(future)* `seed_dev.py` | Seed a local org/project/catalog sample | planned |
| *(future)* `check_links.py` | Validate docs links in CI | planned |
| *(future)* `migrate_check.py` | Verify a clean DB migrates and downgrades | planned |

## `export_openapi.py`

```bash
uv run python -m scripts.export_openapi openapi.json
# or
make openapi
```

What it does:

1. Imports `create_app` from `app.main`.
2. Builds the app (no lifespan; no DB/Redis/Temporal connection).
3. Calls `app.openapi()` and writes indented JSON to the given path.
4. Prints the output path.

Notes:

- The frontend consumes `openapi.json` for type/code generation. Regenerate it whenever routes,
  schemas, status codes or error shapes change, and commit the changed artifact if the repo tracks
  it (currently `.gitignore` excludes `openapi.json`; share it through the build/artifact).
- Importing the app loads all module routers via the registry. A broken module import fails the
  script — which is useful in CI.
- No auth is configured for the OpenAPI docs; do not add secrets to route descriptions.
- The script accepts one optional argument: output path (default `openapi.json`).
- It is not an installer or a server; do not add network calls.

## Writing a script

- Put it in this folder with a `if __name__ == "__main__":` entrypoint.
- Import application factories/settings; do not duplicate config parsing.
- Accept explicit arguments (argparse) rather than relying on ambient state.
- Be idempotent and safe: scripts often run twice in CI.
- Never print secrets/tokens. Never require production credentials.
- For destructive operations (drop DB, purge artifacts), require an explicit `--yes` flag and
  document the blast radius in the module/docstring.
- Add it to the [`Makefile`](../Makefile) if it is a common developer action.
- Add a short test for argument parsing/pure logic when practical.

## Related

- [Backend overview](../README.md)
- [Running](../docs/running.md)
- [API contract](../../docs/product_context/api-data-structure.md)
