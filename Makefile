.DEFAULT_GOAL := help
COMPOSE := docker compose

help: ## Show targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

install: ## Install deps locally (uv)
	uv sync

up: ## Start the stack (build if needed)
	$(COMPOSE) up -d --build

down: ## Stop the stack (keeps volumes)
	$(COMPOSE) down

logs: ## Tail api + worker logs
	$(COMPOSE) logs -f api worker

ps: ## Show service status
	$(COMPOSE) ps -a

migrate: ## Apply migrations
	$(COMPOSE) run --rm migrate

revision: ## New migration: make revision m="message"
	$(COMPOSE) run --rm migrate alembic revision --autogenerate -m "$(m)"

shell: ## Shell in the api container
	$(COMPOSE) exec api bash

lint: ## Ruff + mypy + import contracts
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy app
	uv run lint-imports
	uv run python -m scripts.validate_skills

format: ## Format code
	uv run ruff format .
	uv run ruff check . --fix

test: ## Run tests
	uv run pytest

openapi: ## Export openapi.json for the frontend codegen
	uv run python -m scripts.export_openapi openapi.json

schema-dump: ## Dump the current DB schema (DDL) to docs/database-schema.sql
	@head -15 docs/database-schema.sql > docs/.schema-header.sql
	@{ cat docs/.schema-header.sql; $(COMPOSE) exec -T postgres pg_dump -U octopoda -d octopoda \
		--schema-only --no-owner --no-privileges --exclude-table=public.alembic_version \
		| grep -vE '^\\(restrict|unrestrict) '; } > docs/database-schema.sql.tmp
	@mv docs/database-schema.sql.tmp docs/database-schema.sql && rm -f docs/.schema-header.sql
	@echo "wrote docs/database-schema.sql"

r2-provision: ## Create/verify the R2 assets bucket, r2.dev URL and CORS (idempotent)
	uv run python -m scripts.r2_provision

sync-icons: ## Upload AWS icons (../asset) to R2 and upsert catalog.icons (idempotent)
	uv run python -m scripts.sync_icons

catalog-fetch: ## Download the pinned AWS provider schema and trim it into catalog/aws/<version>/ (network)
	uv run python -m scripts.catalog_schema

catalog-generate: ## Parse the provider docs into defaults/enums snapshots (offline: pass -- --reuse)
	uv run python -m scripts.catalog_generate

catalog-check: ## Validate definitions + generated artifacts (no network, no database)
	uv run python -m scripts.seed_catalog --check

catalog-verify: ## Verify the committed provider surface is current (needs the .cache from catalog-fetch)
	uv run python -m scripts.catalog_schema --check
	uv run python -m scripts.catalog_generate --check --reuse

seed-catalog: ## Upsert catalog.* from the definitions + generated provider surface (idempotent)
	uv run python -m scripts.seed_catalog

cost-check: ## Validate the cost rate cards (no database)
	uv run python -m scripts.seed_cost_rates --check

seed-cost-rates: ## Upsert cost.skus from app/modules/cost/rate_cards (idempotent)
	uv run python -m scripts.seed_cost_rates

ingest-aws-prices: ## Ingest AWS Price List prices into cost.skus (network; args="--regions us-east-1")
	uv run python -m scripts.ingest_aws_prices $(args)

agents-ingest: ## Ingest the agents' RAG corpus into agents.knowledge_chunks (idempotent; embeds if AGENTS_EMBEDDING_MODEL)
	uv run python -m scripts.agents_ingest $(args)

agents-eval: ## Live agent eval (needs a model provider): prompts → valid-proposal rate, tokens, latency → docs/agents-eval.md
	uv run python -m scripts.agents_eval $(args)

catalog-icons: ## Suggest icon keys: make catalog-icons q=lambda
	uv run python -m scripts.catalog_icons --query "$(q)"

image: ## Build the production runtime image
	docker build --target runtime -t octopoda-backend:runtime .

.PHONY: help install up down logs ps migrate revision shell lint format test openapi schema-dump r2-provision sync-icons catalog-fetch catalog-generate catalog-check catalog-verify seed-catalog cost-check seed-cost-rates ingest-aws-prices catalog-icons image
