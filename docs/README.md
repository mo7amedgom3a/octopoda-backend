# Backend documentation

These documents describe **how the backend is put together and how to work on it**. They are
written against the code in this repository and the product contract in
[`../../docs/product_context/`](../../docs/product_context/). When they disagree, the product
contract and the code win; fix the document in the same PR.

> **Status (1 Dec 2026):** implementation status varies by module; consult each module's status
> section and the code before assuming behaviour. The internal agent API and deterministic mock
> runtime are available; see the [agent API and frontend guide](agent-api.md).

| Document | Read it when you need to… |
| --- | --- |
| [`architecture.md`](architecture.md) | Understand the system: runtime topology, module dependency rules, change-set and sync flows, data ownership, security, invariants, open decisions |
| [`data-model.md`](data-model.md) | 73-table schema, UUIDv7/no-FK conventions, graph storage, module ownership |
| [`../../docs/backend-architecture-design.md`](../../docs/backend-architecture-design.md) | Visual design guide: 13 pages covering runtime, modules, workflows, database, Redis/S3, Temporal and Docker |
| [`../../docs/octopoda-backend-architecture.drawio`](../../docs/octopoda-backend-architecture.drawio) | Editable draw.io architecture/workflow/infrastructure diagram |
| [`running.md`](running.md) | Run the stack with Docker Compose, work on the host, reset data, migrate, troubleshoot |
| [`agent-api.md`](agent-api.md) | Call the internal agent API, inspect inputs/outputs, stream events, and integrate the frontend |
| [`contributing.md`](contributing.md) | Add a module, use case, route, workflow or migration; follow layer rules; test and review |
| [`../README.md`](../README.md) | Get the backend overview, stack, module map and quick start |
| [`../app/modules/README.md`](../app/modules/README.md) | Understand the module template and how modules collaborate |
| [`../app/core/README.md`](../app/core/README.md) | Use the shared kernel (config, DB, Redis, Temporal, logging, errors, IDs) |

## Documentation rules

1. **One README per bounded context.** It describes purpose, boundaries, use cases, planned
   API, owned data, dependencies and tests. Update it with the code.
2. **Status is explicit.** Use “implemented”, “wired”, “scaffold” or “planned” — never imply
   working behaviour from a file's existence.
3. **Link, don't copy.** Product rules live in `docs/product_context/`; module contracts live
   in the module README; shared layer rules live in `app/modules/README.md`.
4. **Every diagram has a text explanation.** Mermaid renders on GitHub, but the rule must be
   readable in a terminal and reviewable in a diff.
5. **No secrets, customer data or real cloud identifiers** in examples. Use the sample
   `orders-api` system from the product docs.

## Source of truth

| Question | Source |
| --- | --- |
| Why does Octopoda exist, for whom, what is MVP? | [`05-product-vision.md`](../../docs/product_context/05-product-vision.md), [`06-prd-v3.md`](../../docs/product_context/06-prd-v3.md) |
| What are the non-negotiable warehouse rules? | [`08-architecture-sync-contracts.md`](../../docs/product_context/08-architecture-sync-contracts.md) |
| What should the API and payloads look like? | [`api-data-structure.md`](../../docs/product_context/api-data-structure.md) |
| What is the target data model? | [`data-layer.md`](../../docs/product_context/data-layer.md) |
| What is the stack? | [`tools.md`](../../docs/product_context/tools.md), this repository |
| What is actually implemented? | The code and the status tables in these READMEs |
