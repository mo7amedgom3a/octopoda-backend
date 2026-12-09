-- =============================================================================
-- Octopoda — full database schema (PostgreSQL 17 + pgvector 0.8)
--
-- Generated with:  make schema-dump
--   pg_dump --schema-only --no-owner --no-privileges (alembic_version excluded)
-- Migration head:  0003_catalog_icons
--
-- 13 schemas (one per module + core), 75 tables, PKs and indexes only.
-- By design there are NO foreign keys, CHECK constraints, triggers, functions
-- or column defaults: the backend enforces every rule (docs/data-model.md).
--
-- This file is a reference snapshot. Alembic migrations remain the source of
-- truth for changing the schema; regenerate this file after each migration.
-- =============================================================================

--
-- PostgreSQL database dump
--


-- Dumped from database version 17.12 (Debian 17.12-1.pgdg13+1)
-- Dumped by pg_dump version 17.12 (Debian 17.12-1.pgdg13+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: agents; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA agents;


--
-- Name: audit; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA audit;


--
-- Name: catalog; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA catalog;


--
-- Name: core; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA core;


--
-- Name: cost; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA cost;


--
-- Name: evidence; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA evidence;


--
-- Name: execution; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA execution;


--
-- Name: git; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA git;


--
-- Name: identity; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA identity;


--
-- Name: layout; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA layout;


--
-- Name: projects; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA projects;


--
-- Name: sync; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA sync;


--
-- Name: terraform; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA terraform;


--
-- Name: versions; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA versions;


--
-- Name: warehouse; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA warehouse;


--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: checkpoint_blobs; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.checkpoint_blobs (
    thread_id text NOT NULL,
    checkpoint_ns text DEFAULT ''::text NOT NULL,
    channel text NOT NULL,
    version text NOT NULL,
    type text NOT NULL,
    blob bytea
);


--
-- Name: checkpoint_migrations; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.checkpoint_migrations (
    v integer NOT NULL
);


--
-- Name: checkpoint_writes; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.checkpoint_writes (
    thread_id text NOT NULL,
    checkpoint_ns text DEFAULT ''::text NOT NULL,
    checkpoint_id text NOT NULL,
    task_id text NOT NULL,
    idx integer NOT NULL,
    channel text NOT NULL,
    type text,
    blob bytea NOT NULL,
    task_path text DEFAULT ''::text NOT NULL
);


--
-- Name: checkpoints; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.checkpoints (
    thread_id text NOT NULL,
    checkpoint_ns text DEFAULT ''::text NOT NULL,
    checkpoint_id text NOT NULL,
    parent_checkpoint_id text,
    type text,
    checkpoint jsonb NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: knowledge_chunks; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.knowledge_chunks (
    id uuid NOT NULL,
    org_id uuid,
    corpus character varying(64) NOT NULL,
    source_uri text NOT NULL,
    service character varying(64),
    region character varying(32),
    content text NOT NULL,
    metadata jsonb NOT NULL,
    embedding public.vector(1024),
    created_at timestamp with time zone NOT NULL,
    title text NOT NULL,
    content_hash character varying(64) NOT NULL
);


--
-- Name: llm_calls; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.llm_calls (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    run_id uuid NOT NULL,
    agent character varying(32) NOT NULL,
    node character varying(64) NOT NULL,
    model character varying(128) NOT NULL,
    input_tokens integer NOT NULL,
    output_tokens integer NOT NULL,
    latency_ms integer NOT NULL,
    cost_micros bigint NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: messages; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.messages (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    session_id uuid NOT NULL,
    seq integer NOT NULL,
    role character varying(32) NOT NULL,
    content jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: runs; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.runs (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    session_id uuid NOT NULL,
    workflow_id character varying(255),
    model character varying(128) NOT NULL,
    status character varying(32) NOT NULL,
    input_tokens integer NOT NULL,
    output_tokens integer NOT NULL,
    cost_micros bigint NOT NULL,
    proposal_id uuid,
    error jsonb,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone,
    agent character varying(32) NOT NULL,
    report jsonb,
    last_seq integer NOT NULL
);


--
-- Name: sessions; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.sessions (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    architecture_id uuid,
    user_id uuid,
    client character varying(64) NOT NULL,
    status character varying(32) NOT NULL,
    state jsonb NOT NULL,
    token_budget integer,
    tokens_used integer NOT NULL,
    closed_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: tool_calls; Type: TABLE; Schema: agents; Owner: -
--

CREATE TABLE agents.tool_calls (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    session_id uuid,
    run_id uuid,
    actor jsonb NOT NULL,
    tool character varying(64) NOT NULL,
    args jsonb NOT NULL,
    result jsonb,
    status character varying(32) NOT NULL,
    policy_decision character varying(32) NOT NULL,
    latency_ms integer,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: events; Type: TABLE; Schema: audit; Owner: -
--

CREATE TABLE audit.events (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    actor_type character varying(32) NOT NULL,
    actor_id character varying(64) NOT NULL,
    actor jsonb NOT NULL,
    action character varying(64) NOT NULL,
    subject_type character varying(32) NOT NULL,
    subject_id character varying(64) NOT NULL,
    project_id uuid,
    architecture_id uuid,
    detail jsonb,
    request_id character varying(64),
    ip inet,
    user_agent text,
    occurred_at timestamp with time zone NOT NULL
);


--
-- Name: canonical_attributes; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.canonical_attributes (
    id character varying(64) NOT NULL,
    name text NOT NULL,
    value_type character varying(32) NOT NULL,
    unit character varying(16),
    enum_values text[]
);


--
-- Name: canonical_categories; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.canonical_categories (
    id character varying(64) NOT NULL,
    name text NOT NULL,
    parent_id character varying(64),
    sort_order integer NOT NULL
);


--
-- Name: canonical_kind_attributes; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.canonical_kind_attributes (
    kind_id character varying(64) NOT NULL,
    attribute_id character varying(64) NOT NULL,
    required boolean NOT NULL
);


--
-- Name: canonical_kinds; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.canonical_kinds (
    id character varying(64) NOT NULL,
    category_id character varying(64) NOT NULL,
    name text NOT NULL,
    is_container boolean NOT NULL,
    description text,
    icon_key text
);


--
-- Name: category_mappings; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.category_mappings (
    provider_category_id uuid NOT NULL,
    canonical_category_id character varying(64) NOT NULL
);


--
-- Name: companion_rules; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.companion_rules (
    id uuid NOT NULL,
    owner_type_id uuid NOT NULL,
    companion_type_id uuid NOT NULL,
    handle_template text NOT NULL,
    required boolean NOT NULL,
    condition text,
    config jsonb NOT NULL,
    hidden_by_default boolean NOT NULL
);


--
-- Name: connection_implementations; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.connection_implementations (
    id uuid NOT NULL,
    connection_rule_id uuid NOT NULL,
    provider_id character varying(16) NOT NULL,
    from_type_id uuid,
    to_type_id uuid,
    injects jsonb NOT NULL,
    default_actions text[] NOT NULL,
    compiles text[] NOT NULL
);


--
-- Name: connection_rules; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.connection_rules (
    id uuid NOT NULL,
    from_kind_id character varying(64) NOT NULL,
    to_kind_id character varying(64) NOT NULL,
    intent character varying(32) NOT NULL
);


--
-- Name: containment_rules; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.containment_rules (
    parent_type_id uuid NOT NULL,
    child_type_id uuid NOT NULL,
    via_attribute text NOT NULL,
    required boolean NOT NULL,
    preferred_where jsonb
);


--
-- Name: icon_variants; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.icon_variants (
    id uuid NOT NULL,
    icon_id uuid NOT NULL,
    size smallint NOT NULL,
    theme character varying(32) NOT NULL,
    object_key text NOT NULL,
    content_type character varying(64) NOT NULL,
    bytes integer NOT NULL,
    sha256 character varying(64) NOT NULL,
    source_path text NOT NULL,
    uploaded_at timestamp with time zone NOT NULL
);


--
-- Name: icons; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.icons (
    id uuid NOT NULL,
    key character varying(255) NOT NULL,
    provider_id character varying(16) NOT NULL,
    icon_set character varying(32) NOT NULL,
    slug character varying(255) NOT NULL,
    name text NOT NULL,
    service_name text,
    category character varying(64),
    category_name text,
    source_prefix character varying(32) NOT NULL,
    storage_prefix text NOT NULL,
    release date NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: kind_mappings; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.kind_mappings (
    canonical_kind_id character varying(64) NOT NULL,
    resource_type_id uuid NOT NULL,
    fidelity character varying(32) NOT NULL,
    notes text
);


--
-- Name: policy_rules; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.policy_rules (
    id character varying(64) NOT NULL,
    tool character varying(32) NOT NULL,
    provider_id character varying(16),
    severity character varying(32) NOT NULL,
    title text NOT NULL,
    description text,
    resource_type_ids uuid[] NOT NULL,
    frameworks text[] NOT NULL,
    fix_template jsonb
);


--
-- Name: provider_categories; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.provider_categories (
    id uuid NOT NULL,
    provider_id character varying(16) NOT NULL,
    slug character varying(64) NOT NULL,
    name text NOT NULL,
    parent_id uuid
);


--
-- Name: providers; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.providers (
    id character varying(16) NOT NULL,
    name text NOT NULL,
    iac_namespaces text[] NOT NULL,
    status character varying(32) NOT NULL
);


--
-- Name: region_availability; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.region_availability (
    resource_type_id uuid NOT NULL,
    region_code character varying(32) NOT NULL,
    provider_id character varying(16) NOT NULL,
    available boolean NOT NULL,
    checked_at timestamp with time zone NOT NULL
);


--
-- Name: regions; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.regions (
    provider_id character varying(16) NOT NULL,
    code character varying(32) NOT NULL,
    name text NOT NULL,
    geography text,
    country_code character varying(2),
    zones text[] NOT NULL,
    sovereign boolean NOT NULL
);


--
-- Name: resource_attributes; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.resource_attributes (
    resource_type_id uuid NOT NULL,
    path text NOT NULL,
    value_type character varying(32) NOT NULL,
    default_value jsonb,
    sensitive boolean NOT NULL,
    forces_replacement boolean NOT NULL,
    canonical_attribute_id character varying(64),
    transform jsonb
);


--
-- Name: resource_schema_versions; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.resource_schema_versions (
    id uuid NOT NULL,
    resource_type_id uuid NOT NULL,
    source text NOT NULL,
    source_version character varying(32) NOT NULL,
    kind_version integer NOT NULL,
    json_schema jsonb NOT NULL,
    defaults jsonb NOT NULL,
    ui_hints jsonb NOT NULL,
    required_attrs text[] NOT NULL,
    schema_hash character varying(64) NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: resource_types; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.resource_types (
    id uuid NOT NULL,
    provider_id character varying(16) NOT NULL,
    service_id uuid NOT NULL,
    type_key character varying(128) NOT NULL,
    native_type text,
    display_name text NOT NULL,
    scope_level character varying(32) NOT NULL,
    role character varying(32) NOT NULL,
    is_container boolean NOT NULL,
    latest_schema_version_id uuid
);


--
-- Name: scope_levels; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.scope_levels (
    provider_id character varying(16) NOT NULL,
    id character varying(32) NOT NULL,
    name text NOT NULL,
    depth integer NOT NULL,
    parent_id character varying(32),
    is_billing_boundary boolean NOT NULL,
    is_location boolean NOT NULL
);


--
-- Name: services; Type: TABLE; Schema: catalog; Owner: -
--

CREATE TABLE catalog.services (
    id uuid NOT NULL,
    provider_id character varying(16) NOT NULL,
    slug character varying(64) NOT NULL,
    name text NOT NULL,
    category_id uuid,
    pricing_code text,
    docs_url text,
    icon_key text,
    lifecycle character varying(32) NOT NULL
);


--
-- Name: idempotency_keys; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.idempotency_keys (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    scope character varying(128) NOT NULL,
    key character varying(255) NOT NULL,
    request_hash character varying(64) NOT NULL,
    status_code integer,
    response jsonb,
    expires_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: outbox_events; Type: TABLE; Schema: core; Owner: -
--

CREATE TABLE core.outbox_events (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    event_type character varying(64) NOT NULL,
    aggregate_type character varying(32) NOT NULL,
    aggregate_id uuid NOT NULL,
    architecture_id uuid,
    revision bigint,
    payload jsonb NOT NULL,
    occurred_at timestamp with time zone NOT NULL,
    published_at timestamp with time zone,
    attempts integer NOT NULL,
    last_error text
);


--
-- Name: price_sources; Type: TABLE; Schema: cost; Owner: -
--

CREATE TABLE cost.price_sources (
    id uuid NOT NULL,
    provider character varying(16) NOT NULL,
    kind character varying(32) NOT NULL,
    name character varying(255) NOT NULL,
    source_url text,
    effective_date date NOT NULL,
    checksum character varying(64) NOT NULL,
    sku_count integer NOT NULL,
    fetched_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: skus; Type: TABLE; Schema: cost; Owner: -
--

CREATE TABLE cost.skus (
    id uuid NOT NULL,
    provider character varying(16) NOT NULL,
    service_code character varying(64) NOT NULL,
    region character varying(32) NOT NULL,
    sku_code character varying(128) NOT NULL,
    purchase_option character varying(32) NOT NULL,
    billing_unit character varying(32) NOT NULL,
    attributes jsonb NOT NULL,
    tiers jsonb NOT NULL,
    currency character varying(3) NOT NULL,
    source character varying(32) NOT NULL,
    effective_date date NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: usage_assumptions; Type: TABLE; Schema: cost; Owner: -
--

CREATE TABLE cost.usage_assumptions (
    architecture_id uuid NOT NULL,
    org_id uuid NOT NULL,
    profile character varying(16) NOT NULL,
    usage_overrides jsonb NOT NULL,
    service_usage jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: cost_estimates; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.cost_estimates (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    version_id uuid,
    run_id uuid,
    evidence_id uuid,
    total_cents bigint NOT NULL,
    currency character varying(3) NOT NULL,
    basis character varying(32) NOT NULL,
    assumptions jsonb NOT NULL,
    unallocated_cents bigint NOT NULL,
    price_date date NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: cost_lines; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.cost_lines (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    estimate_id uuid NOT NULL,
    component_id uuid,
    label text NOT NULL,
    monthly_cents bigint NOT NULL,
    usage jsonb NOT NULL,
    price_refs jsonb NOT NULL
);


--
-- Name: evidence; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.evidence (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    version_id uuid,
    run_id uuid,
    type character varying(32) NOT NULL,
    source character varying(64) NOT NULL,
    source_version character varying(32),
    idempotency_key character varying(255) NOT NULL,
    payload jsonb NOT NULL,
    observed_at timestamp with time zone NOT NULL,
    superseded_by uuid,
    orphaned_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: evidence_targets; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.evidence_targets (
    org_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    target_type character varying(32) NOT NULL,
    target_id uuid NOT NULL
);


--
-- Name: finding_waivers; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.finding_waivers (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    fingerprint character varying(128) NOT NULL,
    reason text NOT NULL,
    waived_by uuid NOT NULL,
    expires_at timestamp with time zone,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: findings; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.findings (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    version_id uuid,
    run_id uuid,
    rule_id character varying(64) NOT NULL,
    tool character varying(32) NOT NULL,
    severity character varying(32) NOT NULL,
    component_id uuid,
    connection_id uuid,
    title text NOT NULL,
    message text NOT NULL,
    frameworks text[] NOT NULL,
    file text,
    line integer,
    fix jsonb,
    fingerprint character varying(128) NOT NULL,
    status character varying(32) NOT NULL,
    first_seen_at timestamp with time zone NOT NULL,
    last_seen_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone NOT NULL,
    orphaned_at timestamp with time zone
);


--
-- Name: run_steps; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.run_steps (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    run_id uuid NOT NULL,
    name character varying(32) NOT NULL,
    status character varying(32) NOT NULL,
    attempt integer NOT NULL,
    duration_ms integer,
    output jsonb,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: runs; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.runs (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    version_id uuid,
    graph_revision bigint,
    kind character varying(32) NOT NULL,
    trigger character varying(32) NOT NULL,
    status character varying(32) NOT NULL,
    requested_by jsonb NOT NULL,
    workflow_id character varying(255),
    sandbox_id character varying(255),
    plan_summary jsonb,
    tool_versions jsonb NOT NULL,
    artifacts jsonb NOT NULL,
    error jsonb,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: scan_policies; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.scan_policies (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    auto_scan boolean DEFAULT false NOT NULL,
    updated_by jsonb,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: version_watch; Type: TABLE; Schema: evidence; Owner: -
--

CREATE TABLE evidence.version_watch (
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    project_id uuid NOT NULL,
    last_version_id uuid NOT NULL,
    scan_pending boolean DEFAULT false NOT NULL,
    run_id uuid,
    processed_at timestamp with time zone NOT NULL
);


--
-- Name: terminal_tickets; Type: TABLE; Schema: execution; Owner: -
--

CREATE TABLE execution.terminal_tickets (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    workspace_id uuid NOT NULL,
    issued_to jsonb NOT NULL,
    jti character varying(64) NOT NULL,
    node_id character varying(128),
    issued_at timestamp with time zone NOT NULL,
    expires_at timestamp with time zone NOT NULL
);


--
-- Name: workspaces; Type: TABLE; Schema: execution; Owner: -
--

CREATE TABLE execution.workspaces (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    created_by jsonb NOT NULL,
    profile character varying(32) NOT NULL,
    image_key character varying(32) NOT NULL,
    status character varying(32) NOT NULL,
    node_id character varying(128),
    container_id character varying(128),
    runtime character varying(32),
    workflow_id character varying(255),
    error jsonb,
    idempotency_key character varying(255) NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    ready_at timestamp with time zone,
    deleted_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    architecture_id uuid
);


--
-- Name: ci_syncs; Type: TABLE; Schema: git; Owner: -
--

CREATE TABLE git.ci_syncs (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    repository_id uuid NOT NULL,
    commit_sha character varying(64) NOT NULL,
    branch text,
    base_commit character varying(64),
    pr_number integer,
    import_job_id uuid,
    version_id uuid,
    report jsonb,
    verdict character varying(32),
    created_at timestamp with time zone NOT NULL
);


--
-- Name: installations; Type: TABLE; Schema: git; Owner: -
--

CREATE TABLE git.installations (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    provider character varying(32) NOT NULL,
    external_id character varying(64) NOT NULL,
    account_login text NOT NULL,
    account_type character varying(32) NOT NULL,
    status character varying(32) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: pr_comments; Type: TABLE; Schema: git; Owner: -
--

CREATE TABLE git.pr_comments (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    repository_id uuid NOT NULL,
    pr_number integer NOT NULL,
    ci_sync_id uuid,
    external_comment_id character varying(64),
    markdown_hash character varying(64) NOT NULL,
    posted_at timestamp with time zone NOT NULL
);


--
-- Name: pull_requests; Type: TABLE; Schema: git; Owner: -
--

CREATE TABLE git.pull_requests (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    repository_id uuid NOT NULL,
    proposal_id uuid,
    change_set_id uuid,
    number integer,
    url text,
    branch text NOT NULL,
    state character varying(32) NOT NULL,
    head_sha character varying(64),
    merge_commit_sha character varying(64),
    version_id uuid,
    opened_at timestamp with time zone,
    merged_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    ci_sync_id uuid,
    base_branch text NOT NULL
);


--
-- Name: repositories; Type: TABLE; Schema: git; Owner: -
--

CREATE TABLE git.repositories (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    provider character varying(32) NOT NULL,
    full_name text NOT NULL,
    root_path text NOT NULL,
    default_branch text NOT NULL,
    installation_ref text,
    ci_token_id uuid,
    disconnected_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    architecture_id uuid,
    installation_id uuid,
    root_paths jsonb,
    branches jsonb
);


--
-- Name: webhook_deliveries; Type: TABLE; Schema: git; Owner: -
--

CREATE TABLE git.webhook_deliveries (
    id uuid NOT NULL,
    org_id uuid,
    provider character varying(32) NOT NULL,
    delivery_id character varying(128) NOT NULL,
    event character varying(64) NOT NULL,
    signature_valid boolean NOT NULL,
    payload_uri text,
    status character varying(32) NOT NULL,
    error jsonb,
    received_at timestamp with time zone NOT NULL,
    processed_at timestamp with time zone
);


--
-- Name: api_tokens; Type: TABLE; Schema: identity; Owner: -
--

CREATE TABLE identity.api_tokens (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    name text NOT NULL,
    kind character varying(32) NOT NULL,
    token_prefix character varying(32) NOT NULL,
    secret_hash text NOT NULL,
    scopes text[] NOT NULL,
    project_ids uuid[],
    tool_permissions jsonb NOT NULL,
    created_by uuid,
    last_used_at timestamp with time zone,
    expires_at timestamp with time zone,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: entitlements; Type: TABLE; Schema: identity; Owner: -
--

CREATE TABLE identity.entitlements (
    org_id uuid NOT NULL,
    plan character varying(32) NOT NULL,
    limits jsonb NOT NULL,
    granted_by uuid,
    starts_at timestamp with time zone NOT NULL,
    ends_at timestamp with time zone,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: invitations; Type: TABLE; Schema: identity; Owner: -
--

CREATE TABLE identity.invitations (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    email text NOT NULL,
    role character varying(32) NOT NULL,
    token_hash text NOT NULL,
    invited_by uuid NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    accepted_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: memberships; Type: TABLE; Schema: identity; Owner: -
--

CREATE TABLE identity.memberships (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    user_id uuid NOT NULL,
    role character varying(32) NOT NULL,
    can_approve_proofs boolean NOT NULL,
    invited_by uuid,
    removed_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: organizations; Type: TABLE; Schema: identity; Owner: -
--

CREATE TABLE identity.organizations (
    id uuid NOT NULL,
    slug character varying(64) NOT NULL,
    name text NOT NULL,
    plan character varying(32) NOT NULL,
    home_region character varying(32) NOT NULL,
    settings jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: users; Type: TABLE; Schema: identity; Owner: -
--

CREATE TABLE identity.users (
    id uuid NOT NULL,
    external_subject text NOT NULL,
    email text NOT NULL,
    name text,
    avatar_url text,
    last_seen_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: layouts; Type: TABLE; Schema: layout; Owner: -
--

CREATE TABLE layout.layouts (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    view_id character varying(64) NOT NULL,
    user_id uuid,
    lens character varying(32) NOT NULL,
    revision bigint NOT NULL,
    viewport jsonb NOT NULL,
    nodes jsonb NOT NULL,
    edges jsonb NOT NULL,
    hidden text[] NOT NULL,
    updated_by uuid,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: architecture_targets; Type: TABLE; Schema: projects; Owner: -
--

CREATE TABLE projects.architecture_targets (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    provider character varying(32) NOT NULL,
    scope_level character varying(32) NOT NULL,
    scope_alias text NOT NULL,
    default_region character varying(32) NOT NULL,
    provider_schema_version text,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: architectures; Type: TABLE; Schema: projects; Owner: -
--

CREATE TABLE projects.architectures (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    slug character varying(64) NOT NULL,
    name text NOT NULL,
    provider character varying(32) NOT NULL,
    region character varying(32) NOT NULL,
    environment character varying(32) NOT NULL,
    description text,
    created_by uuid,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    archived_at timestamp with time zone
);


--
-- Name: projects; Type: TABLE; Schema: projects; Owner: -
--

CREATE TABLE projects.projects (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    slug character varying(64) NOT NULL,
    name text NOT NULL,
    description text,
    created_by uuid,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    archived_at timestamp with time zone
);


--
-- Name: adapter_manifests; Type: TABLE; Schema: sync; Owner: -
--

CREATE TABLE sync.adapter_manifests (
    id uuid NOT NULL,
    component character varying(64) NOT NULL,
    contract_version character varying(16) NOT NULL,
    schema_version character varying(16) NOT NULL,
    manifest jsonb NOT NULL,
    enabled boolean NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: adapter_states; Type: TABLE; Schema: sync; Owner: -
--

CREATE TABLE sync.adapter_states (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    component character varying(64) NOT NULL,
    status character varying(32) NOT NULL,
    last_attempt_at timestamp with time zone,
    last_success_at timestamp with time zone,
    lag_seconds integer,
    expected_interval_s integer,
    coverage jsonb,
    cursor text,
    error jsonb,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: quarantine_items; Type: TABLE; Schema: sync; Owner: -
--

CREATE TABLE sync.quarantine_items (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    component character varying(64) NOT NULL,
    reason_code character varying(64) NOT NULL,
    payload_uri text,
    payload jsonb,
    attempts integer NOT NULL,
    status character varying(32) NOT NULL,
    replayed_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: sync_attempts; Type: TABLE; Schema: sync; Owner: -
--

CREATE TABLE sync.sync_attempts (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    component character varying(64) NOT NULL,
    trigger character varying(64) NOT NULL,
    idempotency_key character varying(255),
    status character varying(32) NOT NULL,
    change_set_id uuid,
    evidence_ids uuid[] NOT NULL,
    error jsonb,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone
);


--
-- Name: export_jobs; Type: TABLE; Schema: terraform; Owner: -
--

CREATE TABLE terraform.export_jobs (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    version_id uuid NOT NULL,
    target character varying(32) NOT NULL,
    status character varying(32) NOT NULL,
    bundle_uri text,
    bundle_hash character varying(64),
    diagnostics jsonb NOT NULL,
    workflow_id character varying(255),
    requested_by jsonb NOT NULL,
    finished_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: file_ownership; Type: TABLE; Schema: terraform; Owner: -
--

CREATE TABLE terraform.file_ownership (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    path text NOT NULL,
    managed_by character varying(32) NOT NULL,
    last_hash character varying(64),
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: import_jobs; Type: TABLE; Schema: terraform; Owner: -
--

CREATE TABLE terraform.import_jobs (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    source character varying(32) NOT NULL,
    format character varying(32) NOT NULL,
    commit_sha character varying(64),
    branch text,
    base_commit character varying(64),
    root_path text,
    plan_uri text,
    files_manifest jsonb NOT NULL,
    status character varying(32) NOT NULL,
    workflow_id character varying(255),
    coverage jsonb NOT NULL,
    unmapped jsonb NOT NULL,
    redaction_count integer NOT NULL,
    change_set_id uuid,
    version_id uuid,
    error jsonb,
    idempotency_key character varying(255) NOT NULL,
    requested_by jsonb NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: plans; Type: TABLE; Schema: terraform; Owner: -
--

CREATE TABLE terraform.plans (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    base_revision integer NOT NULL,
    spec jsonb NOT NULL,
    status character varying(16) NOT NULL,
    summary text,
    validation jsonb,
    run_id uuid,
    created_by jsonb NOT NULL,
    approved_by jsonb,
    approved_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: share_links; Type: TABLE; Schema: versions; Owner: -
--

CREATE TABLE versions.share_links (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    version_id uuid NOT NULL,
    token_hash text NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    created_by uuid NOT NULL,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: version_evidence; Type: TABLE; Schema: versions; Owner: -
--

CREATE TABLE versions.version_evidence (
    org_id uuid NOT NULL,
    version_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: versions; Type: TABLE; Schema: versions; Owner: -
--

CREATE TABLE versions.versions (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    seq integer NOT NULL,
    label character varying(32) NOT NULL,
    parent_version_id uuid,
    change_set_id uuid,
    graph_revision bigint NOT NULL,
    status character varying(32) NOT NULL,
    message text NOT NULL,
    decision_record jsonb,
    manifest jsonb NOT NULL,
    graph_hash character varying(64) NOT NULL,
    schema_version character varying(16) NOT NULL,
    snapshot_uri text,
    layout jsonb,
    source_commit character varying(64),
    created_by jsonb NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: change_sets; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.change_sets (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    base_revision bigint NOT NULL,
    applied_revision bigint,
    origin character varying(32) NOT NULL,
    actor_type character varying(32) NOT NULL,
    actor_id character varying(64) NOT NULL,
    actor jsonb NOT NULL,
    source jsonb NOT NULL,
    idempotency_key character varying(255) NOT NULL,
    ops jsonb NOT NULL,
    status character varying(32) NOT NULL,
    approval_required boolean NOT NULL,
    approved_by uuid,
    approved_at timestamp with time zone,
    rebaseable boolean NOT NULL,
    auto_apply boolean NOT NULL,
    validation jsonb,
    conflict_paths text[] NOT NULL,
    rejection_reason text,
    superseded_by uuid,
    validated_at timestamp with time zone,
    applied_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: component_revisions; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.component_revisions (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    subject_id uuid NOT NULL,
    content_hash bytea NOT NULL,
    document jsonb NOT NULL,
    schema_version character varying(16) NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: components; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.components (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    handle character varying(128) NOT NULL,
    name text NOT NULL,
    canonical_kind_id character varying(64),
    resource_type_key character varying(128) NOT NULL,
    resource_type_id uuid,
    schema_version_id uuid,
    kind_version integer NOT NULL,
    category character varying(64),
    parent_id uuid,
    owned_by_id uuid,
    overrides jsonb NOT NULL,
    injected jsonb NOT NULL,
    tags jsonb NOT NULL,
    ownership jsonb,
    source_refs jsonb NOT NULL,
    extensions jsonb NOT NULL,
    lifecycle character varying(32) NOT NULL,
    current_revision_id uuid,
    created_revision bigint NOT NULL,
    updated_revision bigint NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: conflicts; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.conflicts (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    change_set_id uuid NOT NULL,
    subject_type character varying(32) NOT NULL,
    subject_id uuid NOT NULL,
    path text NOT NULL,
    conflict_type character varying(32) NOT NULL,
    ours jsonb NOT NULL,
    theirs jsonb NOT NULL,
    status character varying(32) NOT NULL,
    resolution character varying(32),
    resolved_by uuid,
    resolved_at timestamp with time zone,
    resolution_change_set_id uuid,
    expires_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: connection_revisions; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.connection_revisions (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    subject_id uuid NOT NULL,
    content_hash bytea NOT NULL,
    document jsonb NOT NULL,
    schema_version character varying(16) NOT NULL,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: connections; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.connections (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    from_component_id uuid NOT NULL,
    to_component_id uuid NOT NULL,
    intent character varying(32) NOT NULL,
    protocol character varying(32),
    port integer,
    actions text[] NOT NULL,
    config jsonb NOT NULL,
    generates text[] NOT NULL,
    lifecycle character varying(32) NOT NULL,
    current_revision_id uuid,
    created_revision bigint NOT NULL,
    updated_revision bigint NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: graph_heads; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.graph_heads (
    architecture_id uuid NOT NULL,
    org_id uuid NOT NULL,
    revision bigint NOT NULL,
    graph_hash character varying(64),
    requirements jsonb NOT NULL,
    variables jsonb NOT NULL,
    last_change_set_id uuid,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: proposals; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.proposals (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    change_set_id uuid NOT NULL,
    title text NOT NULL,
    rationale text,
    created_by jsonb NOT NULL,
    client character varying(64),
    status character varying(32) NOT NULL,
    diff jsonb NOT NULL,
    impact jsonb NOT NULL,
    estimate_delta_cents bigint,
    findings_delta integer,
    decided_by uuid,
    decided_at timestamp with time zone,
    decision_reason text,
    expires_at timestamp with time zone,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL
);


--
-- Name: provenance; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.provenance (
    id uuid NOT NULL,
    org_id uuid NOT NULL,
    architecture_id uuid NOT NULL,
    subject_type character varying(32) NOT NULL,
    subject_id uuid NOT NULL,
    path text NOT NULL,
    authority character varying(32) NOT NULL,
    source character varying(64) NOT NULL,
    ref text,
    change_set_id uuid NOT NULL,
    revision bigint NOT NULL,
    actor jsonb NOT NULL,
    recorded_at timestamp with time zone NOT NULL
);


--
-- Name: revisions; Type: TABLE; Schema: warehouse; Owner: -
--

CREATE TABLE warehouse.revisions (
    architecture_id uuid NOT NULL,
    revision bigint NOT NULL,
    org_id uuid NOT NULL,
    change_set_id uuid NOT NULL,
    ops jsonb NOT NULL,
    changed_component_ids uuid[] NOT NULL,
    changed_connection_ids uuid[] NOT NULL,
    actor jsonb NOT NULL,
    source jsonb NOT NULL,
    graph_hash character varying(64),
    applied_at timestamp with time zone NOT NULL
);


--
-- Name: checkpoint_blobs checkpoint_blobs_pkey; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.checkpoint_blobs
    ADD CONSTRAINT checkpoint_blobs_pkey PRIMARY KEY (thread_id, checkpoint_ns, channel, version);


--
-- Name: checkpoint_migrations checkpoint_migrations_pkey; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.checkpoint_migrations
    ADD CONSTRAINT checkpoint_migrations_pkey PRIMARY KEY (v);


--
-- Name: checkpoint_writes checkpoint_writes_pkey; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.checkpoint_writes
    ADD CONSTRAINT checkpoint_writes_pkey PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx);


--
-- Name: checkpoints checkpoints_pkey; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.checkpoints
    ADD CONSTRAINT checkpoints_pkey PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id);


--
-- Name: knowledge_chunks pk_knowledge_chunks; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.knowledge_chunks
    ADD CONSTRAINT pk_knowledge_chunks PRIMARY KEY (id);


--
-- Name: llm_calls pk_llm_calls; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.llm_calls
    ADD CONSTRAINT pk_llm_calls PRIMARY KEY (id);


--
-- Name: messages pk_messages; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.messages
    ADD CONSTRAINT pk_messages PRIMARY KEY (id);


--
-- Name: runs pk_runs; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.runs
    ADD CONSTRAINT pk_runs PRIMARY KEY (id);


--
-- Name: sessions pk_sessions; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.sessions
    ADD CONSTRAINT pk_sessions PRIMARY KEY (id);


--
-- Name: tool_calls pk_tool_calls; Type: CONSTRAINT; Schema: agents; Owner: -
--

ALTER TABLE ONLY agents.tool_calls
    ADD CONSTRAINT pk_tool_calls PRIMARY KEY (id);


--
-- Name: events pk_events; Type: CONSTRAINT; Schema: audit; Owner: -
--

ALTER TABLE ONLY audit.events
    ADD CONSTRAINT pk_events PRIMARY KEY (id);


--
-- Name: canonical_attributes pk_canonical_attributes; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.canonical_attributes
    ADD CONSTRAINT pk_canonical_attributes PRIMARY KEY (id);


--
-- Name: canonical_categories pk_canonical_categories; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.canonical_categories
    ADD CONSTRAINT pk_canonical_categories PRIMARY KEY (id);


--
-- Name: canonical_kind_attributes pk_canonical_kind_attributes; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.canonical_kind_attributes
    ADD CONSTRAINT pk_canonical_kind_attributes PRIMARY KEY (kind_id, attribute_id);


--
-- Name: canonical_kinds pk_canonical_kinds; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.canonical_kinds
    ADD CONSTRAINT pk_canonical_kinds PRIMARY KEY (id);


--
-- Name: category_mappings pk_category_mappings; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.category_mappings
    ADD CONSTRAINT pk_category_mappings PRIMARY KEY (provider_category_id, canonical_category_id);


--
-- Name: companion_rules pk_companion_rules; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.companion_rules
    ADD CONSTRAINT pk_companion_rules PRIMARY KEY (id);


--
-- Name: connection_implementations pk_connection_implementations; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.connection_implementations
    ADD CONSTRAINT pk_connection_implementations PRIMARY KEY (id);


--
-- Name: connection_rules pk_connection_rules; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.connection_rules
    ADD CONSTRAINT pk_connection_rules PRIMARY KEY (id);


--
-- Name: containment_rules pk_containment_rules; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.containment_rules
    ADD CONSTRAINT pk_containment_rules PRIMARY KEY (parent_type_id, child_type_id);


--
-- Name: icon_variants pk_icon_variants; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.icon_variants
    ADD CONSTRAINT pk_icon_variants PRIMARY KEY (id);


--
-- Name: icons pk_icons; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.icons
    ADD CONSTRAINT pk_icons PRIMARY KEY (id);


--
-- Name: kind_mappings pk_kind_mappings; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.kind_mappings
    ADD CONSTRAINT pk_kind_mappings PRIMARY KEY (canonical_kind_id, resource_type_id);


--
-- Name: policy_rules pk_policy_rules; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.policy_rules
    ADD CONSTRAINT pk_policy_rules PRIMARY KEY (id);


--
-- Name: provider_categories pk_provider_categories; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.provider_categories
    ADD CONSTRAINT pk_provider_categories PRIMARY KEY (id);


--
-- Name: providers pk_providers; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.providers
    ADD CONSTRAINT pk_providers PRIMARY KEY (id);


--
-- Name: region_availability pk_region_availability; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.region_availability
    ADD CONSTRAINT pk_region_availability PRIMARY KEY (resource_type_id, region_code);


--
-- Name: regions pk_regions; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.regions
    ADD CONSTRAINT pk_regions PRIMARY KEY (provider_id, code);


--
-- Name: resource_attributes pk_resource_attributes; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.resource_attributes
    ADD CONSTRAINT pk_resource_attributes PRIMARY KEY (resource_type_id, path);


--
-- Name: resource_schema_versions pk_resource_schema_versions; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.resource_schema_versions
    ADD CONSTRAINT pk_resource_schema_versions PRIMARY KEY (id);


--
-- Name: resource_types pk_resource_types; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.resource_types
    ADD CONSTRAINT pk_resource_types PRIMARY KEY (id);


--
-- Name: scope_levels pk_scope_levels; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.scope_levels
    ADD CONSTRAINT pk_scope_levels PRIMARY KEY (provider_id, id);


--
-- Name: services pk_services; Type: CONSTRAINT; Schema: catalog; Owner: -
--

ALTER TABLE ONLY catalog.services
    ADD CONSTRAINT pk_services PRIMARY KEY (id);


--
-- Name: idempotency_keys pk_idempotency_keys; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.idempotency_keys
    ADD CONSTRAINT pk_idempotency_keys PRIMARY KEY (id);


--
-- Name: outbox_events pk_outbox_events; Type: CONSTRAINT; Schema: core; Owner: -
--

ALTER TABLE ONLY core.outbox_events
    ADD CONSTRAINT pk_outbox_events PRIMARY KEY (id);


--
-- Name: price_sources pk_price_sources; Type: CONSTRAINT; Schema: cost; Owner: -
--

ALTER TABLE ONLY cost.price_sources
    ADD CONSTRAINT pk_price_sources PRIMARY KEY (id);


--
-- Name: skus pk_skus; Type: CONSTRAINT; Schema: cost; Owner: -
--

ALTER TABLE ONLY cost.skus
    ADD CONSTRAINT pk_skus PRIMARY KEY (id);


--
-- Name: usage_assumptions pk_usage_assumptions; Type: CONSTRAINT; Schema: cost; Owner: -
--

ALTER TABLE ONLY cost.usage_assumptions
    ADD CONSTRAINT pk_usage_assumptions PRIMARY KEY (architecture_id);


--
-- Name: cost_estimates pk_cost_estimates; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.cost_estimates
    ADD CONSTRAINT pk_cost_estimates PRIMARY KEY (id);


--
-- Name: cost_lines pk_cost_lines; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.cost_lines
    ADD CONSTRAINT pk_cost_lines PRIMARY KEY (id);


--
-- Name: evidence pk_evidence; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.evidence
    ADD CONSTRAINT pk_evidence PRIMARY KEY (id);


--
-- Name: evidence_targets pk_evidence_targets; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.evidence_targets
    ADD CONSTRAINT pk_evidence_targets PRIMARY KEY (evidence_id, target_type, target_id);


--
-- Name: finding_waivers pk_finding_waivers; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.finding_waivers
    ADD CONSTRAINT pk_finding_waivers PRIMARY KEY (id);


--
-- Name: findings pk_findings; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.findings
    ADD CONSTRAINT pk_findings PRIMARY KEY (id);


--
-- Name: run_steps pk_run_steps; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.run_steps
    ADD CONSTRAINT pk_run_steps PRIMARY KEY (id);


--
-- Name: runs pk_runs; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.runs
    ADD CONSTRAINT pk_runs PRIMARY KEY (id);


--
-- Name: scan_policies pk_scan_policies; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.scan_policies
    ADD CONSTRAINT pk_scan_policies PRIMARY KEY (id);


--
-- Name: version_watch pk_version_watch; Type: CONSTRAINT; Schema: evidence; Owner: -
--

ALTER TABLE ONLY evidence.version_watch
    ADD CONSTRAINT pk_version_watch PRIMARY KEY (architecture_id);


--
-- Name: terminal_tickets pk_terminal_tickets; Type: CONSTRAINT; Schema: execution; Owner: -
--

ALTER TABLE ONLY execution.terminal_tickets
    ADD CONSTRAINT pk_terminal_tickets PRIMARY KEY (id);


--
-- Name: workspaces pk_workspaces; Type: CONSTRAINT; Schema: execution; Owner: -
--

ALTER TABLE ONLY execution.workspaces
    ADD CONSTRAINT pk_workspaces PRIMARY KEY (id);


--
-- Name: ci_syncs pk_ci_syncs; Type: CONSTRAINT; Schema: git; Owner: -
--

ALTER TABLE ONLY git.ci_syncs
    ADD CONSTRAINT pk_ci_syncs PRIMARY KEY (id);


--
-- Name: installations pk_installations; Type: CONSTRAINT; Schema: git; Owner: -
--

ALTER TABLE ONLY git.installations
    ADD CONSTRAINT pk_installations PRIMARY KEY (id);


--
-- Name: pr_comments pk_pr_comments; Type: CONSTRAINT; Schema: git; Owner: -
--

ALTER TABLE ONLY git.pr_comments
    ADD CONSTRAINT pk_pr_comments PRIMARY KEY (id);


--
-- Name: pull_requests pk_pull_requests; Type: CONSTRAINT; Schema: git; Owner: -
--

ALTER TABLE ONLY git.pull_requests
    ADD CONSTRAINT pk_pull_requests PRIMARY KEY (id);


--
-- Name: repositories pk_repositories; Type: CONSTRAINT; Schema: git; Owner: -
--

ALTER TABLE ONLY git.repositories
    ADD CONSTRAINT pk_repositories PRIMARY KEY (id);


--
-- Name: webhook_deliveries pk_webhook_deliveries; Type: CONSTRAINT; Schema: git; Owner: -
--

ALTER TABLE ONLY git.webhook_deliveries
    ADD CONSTRAINT pk_webhook_deliveries PRIMARY KEY (id);


--
-- Name: api_tokens pk_api_tokens; Type: CONSTRAINT; Schema: identity; Owner: -
--

ALTER TABLE ONLY identity.api_tokens
    ADD CONSTRAINT pk_api_tokens PRIMARY KEY (id);


--
-- Name: entitlements pk_entitlements; Type: CONSTRAINT; Schema: identity; Owner: -
--

ALTER TABLE ONLY identity.entitlements
    ADD CONSTRAINT pk_entitlements PRIMARY KEY (org_id);


--
-- Name: invitations pk_invitations; Type: CONSTRAINT; Schema: identity; Owner: -
--

ALTER TABLE ONLY identity.invitations
    ADD CONSTRAINT pk_invitations PRIMARY KEY (id);


--
-- Name: memberships pk_memberships; Type: CONSTRAINT; Schema: identity; Owner: -
--

ALTER TABLE ONLY identity.memberships
    ADD CONSTRAINT pk_memberships PRIMARY KEY (id);


--
-- Name: organizations pk_organizations; Type: CONSTRAINT; Schema: identity; Owner: -
--

ALTER TABLE ONLY identity.organizations
    ADD CONSTRAINT pk_organizations PRIMARY KEY (id);


--
-- Name: users pk_users; Type: CONSTRAINT; Schema: identity; Owner: -
--

ALTER TABLE ONLY identity.users
    ADD CONSTRAINT pk_users PRIMARY KEY (id);


--
-- Name: layouts pk_layouts; Type: CONSTRAINT; Schema: layout; Owner: -
--

ALTER TABLE ONLY layout.layouts
    ADD CONSTRAINT pk_layouts PRIMARY KEY (id);


--
-- Name: architecture_targets pk_architecture_targets; Type: CONSTRAINT; Schema: projects; Owner: -
--

ALTER TABLE ONLY projects.architecture_targets
    ADD CONSTRAINT pk_architecture_targets PRIMARY KEY (id);


--
-- Name: architectures pk_architectures; Type: CONSTRAINT; Schema: projects; Owner: -
--

ALTER TABLE ONLY projects.architectures
    ADD CONSTRAINT pk_architectures PRIMARY KEY (id);


--
-- Name: projects pk_projects; Type: CONSTRAINT; Schema: projects; Owner: -
--

ALTER TABLE ONLY projects.projects
    ADD CONSTRAINT pk_projects PRIMARY KEY (id);


--
-- Name: adapter_manifests pk_adapter_manifests; Type: CONSTRAINT; Schema: sync; Owner: -
--

ALTER TABLE ONLY sync.adapter_manifests
    ADD CONSTRAINT pk_adapter_manifests PRIMARY KEY (id);


--
-- Name: adapter_states pk_adapter_states; Type: CONSTRAINT; Schema: sync; Owner: -
--

ALTER TABLE ONLY sync.adapter_states
    ADD CONSTRAINT pk_adapter_states PRIMARY KEY (id);


--
-- Name: quarantine_items pk_quarantine_items; Type: CONSTRAINT; Schema: sync; Owner: -
--

ALTER TABLE ONLY sync.quarantine_items
    ADD CONSTRAINT pk_quarantine_items PRIMARY KEY (id);


--
-- Name: sync_attempts pk_sync_attempts; Type: CONSTRAINT; Schema: sync; Owner: -
--

ALTER TABLE ONLY sync.sync_attempts
    ADD CONSTRAINT pk_sync_attempts PRIMARY KEY (id);


--
-- Name: export_jobs pk_export_jobs; Type: CONSTRAINT; Schema: terraform; Owner: -
--

ALTER TABLE ONLY terraform.export_jobs
    ADD CONSTRAINT pk_export_jobs PRIMARY KEY (id);


--
-- Name: file_ownership pk_file_ownership; Type: CONSTRAINT; Schema: terraform; Owner: -
--

ALTER TABLE ONLY terraform.file_ownership
    ADD CONSTRAINT pk_file_ownership PRIMARY KEY (id);


--
-- Name: import_jobs pk_import_jobs; Type: CONSTRAINT; Schema: terraform; Owner: -
--

ALTER TABLE ONLY terraform.import_jobs
    ADD CONSTRAINT pk_import_jobs PRIMARY KEY (id);


--
-- Name: plans pk_plans; Type: CONSTRAINT; Schema: terraform; Owner: -
--

ALTER TABLE ONLY terraform.plans
    ADD CONSTRAINT pk_plans PRIMARY KEY (id);


--
-- Name: share_links pk_share_links; Type: CONSTRAINT; Schema: versions; Owner: -
--

ALTER TABLE ONLY versions.share_links
    ADD CONSTRAINT pk_share_links PRIMARY KEY (id);


--
-- Name: version_evidence pk_version_evidence; Type: CONSTRAINT; Schema: versions; Owner: -
--

ALTER TABLE ONLY versions.version_evidence
    ADD CONSTRAINT pk_version_evidence PRIMARY KEY (version_id, evidence_id);


--
-- Name: versions pk_versions; Type: CONSTRAINT; Schema: versions; Owner: -
--

ALTER TABLE ONLY versions.versions
    ADD CONSTRAINT pk_versions PRIMARY KEY (id);


--
-- Name: change_sets pk_change_sets; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.change_sets
    ADD CONSTRAINT pk_change_sets PRIMARY KEY (id);


--
-- Name: component_revisions pk_component_revisions; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.component_revisions
    ADD CONSTRAINT pk_component_revisions PRIMARY KEY (id);


--
-- Name: components pk_components; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.components
    ADD CONSTRAINT pk_components PRIMARY KEY (id);


--
-- Name: conflicts pk_conflicts; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.conflicts
    ADD CONSTRAINT pk_conflicts PRIMARY KEY (id);


--
-- Name: connection_revisions pk_connection_revisions; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.connection_revisions
    ADD CONSTRAINT pk_connection_revisions PRIMARY KEY (id);


--
-- Name: connections pk_connections; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.connections
    ADD CONSTRAINT pk_connections PRIMARY KEY (id);


--
-- Name: graph_heads pk_graph_heads; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.graph_heads
    ADD CONSTRAINT pk_graph_heads PRIMARY KEY (architecture_id);


--
-- Name: proposals pk_proposals; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.proposals
    ADD CONSTRAINT pk_proposals PRIMARY KEY (id);


--
-- Name: provenance pk_provenance; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.provenance
    ADD CONSTRAINT pk_provenance PRIMARY KEY (id);


--
-- Name: revisions pk_revisions; Type: CONSTRAINT; Schema: warehouse; Owner: -
--

ALTER TABLE ONLY warehouse.revisions
    ADD CONSTRAINT pk_revisions PRIMARY KEY (architecture_id, revision);


--
-- Name: checkpoint_blobs_thread_id_idx; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX checkpoint_blobs_thread_id_idx ON agents.checkpoint_blobs USING btree (thread_id);


--
-- Name: checkpoint_writes_thread_id_idx; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX checkpoint_writes_thread_id_idx ON agents.checkpoint_writes USING btree (thread_id);


--
-- Name: checkpoints_thread_id_idx; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX checkpoints_thread_id_idx ON agents.checkpoints USING btree (thread_id);


--
-- Name: ix_knowledge_chunks_corpus_service_region; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_knowledge_chunks_corpus_service_region ON agents.knowledge_chunks USING btree (corpus, service, region);


--
-- Name: ix_knowledge_chunks_embedding; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_knowledge_chunks_embedding ON agents.knowledge_chunks USING hnsw (embedding public.vector_cosine_ops);


--
-- Name: ix_knowledge_chunks_org_id_corpus; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_knowledge_chunks_org_id_corpus ON agents.knowledge_chunks USING btree (org_id, corpus);


--
-- Name: ix_knowledge_chunks_tsv; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_knowledge_chunks_tsv ON agents.knowledge_chunks USING gin (((setweight(to_tsvector('english'::regconfig, COALESCE(title, ''::text)), 'A'::"char") || setweight(to_tsvector('english'::regconfig, COALESCE(content, ''::text)), 'B'::"char"))));


--
-- Name: ix_llm_calls_org_id_created_at; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_llm_calls_org_id_created_at ON agents.llm_calls USING btree (org_id, created_at);


--
-- Name: ix_llm_calls_run_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_llm_calls_run_id ON agents.llm_calls USING btree (run_id);


--
-- Name: ix_messages_org_id_session_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_messages_org_id_session_id ON agents.messages USING btree (org_id, session_id);


--
-- Name: ix_runs_org_id_session_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_runs_org_id_session_id ON agents.runs USING btree (org_id, session_id);


--
-- Name: ix_runs_workflow_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_runs_workflow_id ON agents.runs USING btree (workflow_id);


--
-- Name: ix_sessions_org_id_project_id_created_at; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_sessions_org_id_project_id_created_at ON agents.sessions USING btree (org_id, project_id, created_at);


--
-- Name: ix_sessions_user_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_sessions_user_id ON agents.sessions USING btree (user_id);


--
-- Name: ix_tool_calls_org_id_created_at; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_tool_calls_org_id_created_at ON agents.tool_calls USING btree (org_id, created_at);


--
-- Name: ix_tool_calls_run_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_tool_calls_run_id ON agents.tool_calls USING btree (run_id);


--
-- Name: ix_tool_calls_session_id; Type: INDEX; Schema: agents; Owner: -
--

CREATE INDEX ix_tool_calls_session_id ON agents.tool_calls USING btree (session_id);


--
-- Name: uq_knowledge_chunks_org_id_corpus_source_uri_content_hash; Type: INDEX; Schema: agents; Owner: -
--

CREATE UNIQUE INDEX uq_knowledge_chunks_org_id_corpus_source_uri_content_hash ON agents.knowledge_chunks USING btree (org_id, corpus, source_uri, content_hash) NULLS NOT DISTINCT;


--
-- Name: uq_messages_session_id_seq; Type: INDEX; Schema: agents; Owner: -
--

CREATE UNIQUE INDEX uq_messages_session_id_seq ON agents.messages USING btree (session_id, seq);


--
-- Name: ix_events_org_id_action; Type: INDEX; Schema: audit; Owner: -
--

CREATE INDEX ix_events_org_id_action ON audit.events USING btree (org_id, action);


--
-- Name: ix_events_org_id_actor_id; Type: INDEX; Schema: audit; Owner: -
--

CREATE INDEX ix_events_org_id_actor_id ON audit.events USING btree (org_id, actor_id);


--
-- Name: ix_events_org_id_occurred_at; Type: INDEX; Schema: audit; Owner: -
--

CREATE INDEX ix_events_org_id_occurred_at ON audit.events USING btree (org_id, occurred_at);


--
-- Name: ix_events_org_id_subject_type_subject_id; Type: INDEX; Schema: audit; Owner: -
--

CREATE INDEX ix_events_org_id_subject_type_subject_id ON audit.events USING btree (org_id, subject_type, subject_id);


--
-- Name: ix_canonical_kinds_category_id; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_canonical_kinds_category_id ON catalog.canonical_kinds USING btree (category_id);


--
-- Name: ix_companion_rules_owner_type_id; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_companion_rules_owner_type_id ON catalog.companion_rules USING btree (owner_type_id);


--
-- Name: ix_containment_rules_child_type_id; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_containment_rules_child_type_id ON catalog.containment_rules USING btree (child_type_id);


--
-- Name: ix_icons_provider_id_icon_set_category; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_icons_provider_id_icon_set_category ON catalog.icons USING btree (provider_id, icon_set, category);


--
-- Name: ix_icons_slug; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_icons_slug ON catalog.icons USING btree (slug);


--
-- Name: ix_kind_mappings_resource_type_id; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_kind_mappings_resource_type_id ON catalog.kind_mappings USING btree (resource_type_id);


--
-- Name: ix_policy_rules_tool; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_policy_rules_tool ON catalog.policy_rules USING btree (tool);


--
-- Name: ix_resource_attributes_canonical_attribute_id; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_resource_attributes_canonical_attribute_id ON catalog.resource_attributes USING btree (canonical_attribute_id);


--
-- Name: ix_resource_types_provider_id_service_id; Type: INDEX; Schema: catalog; Owner: -
--

CREATE INDEX ix_resource_types_provider_id_service_id ON catalog.resource_types USING btree (provider_id, service_id);


--
-- Name: uq_connection_implementations_connection_rule_id_provider_id_fr; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_connection_implementations_connection_rule_id_provider_id_fr ON catalog.connection_implementations USING btree (connection_rule_id, provider_id, from_type_id, to_type_id) NULLS NOT DISTINCT;


--
-- Name: uq_connection_rules_from_kind_id_to_kind_id_intent; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_connection_rules_from_kind_id_to_kind_id_intent ON catalog.connection_rules USING btree (from_kind_id, to_kind_id, intent);


--
-- Name: uq_icon_variants_icon_id_size_theme; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_icon_variants_icon_id_size_theme ON catalog.icon_variants USING btree (icon_id, size, theme);


--
-- Name: uq_icon_variants_object_key; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_icon_variants_object_key ON catalog.icon_variants USING btree (object_key);


--
-- Name: uq_icons_key; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_icons_key ON catalog.icons USING btree (key);


--
-- Name: uq_provider_categories_provider_id_slug; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_provider_categories_provider_id_slug ON catalog.provider_categories USING btree (provider_id, slug);


--
-- Name: uq_resource_schema_versions_resource_type_id_source_source_vers; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_resource_schema_versions_resource_type_id_source_source_vers ON catalog.resource_schema_versions USING btree (resource_type_id, source, source_version);


--
-- Name: uq_resource_types_provider_id_type_key; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_resource_types_provider_id_type_key ON catalog.resource_types USING btree (provider_id, type_key);


--
-- Name: uq_services_provider_id_slug; Type: INDEX; Schema: catalog; Owner: -
--

CREATE UNIQUE INDEX uq_services_provider_id_slug ON catalog.services USING btree (provider_id, slug);


--
-- Name: ix_idempotency_keys_expires_at; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX ix_idempotency_keys_expires_at ON core.idempotency_keys USING btree (expires_at);


--
-- Name: ix_outbox_events_aggregate_type_aggregate_id; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX ix_outbox_events_aggregate_type_aggregate_id ON core.outbox_events USING btree (aggregate_type, aggregate_id);


--
-- Name: ix_outbox_events_occurred_at; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX ix_outbox_events_occurred_at ON core.outbox_events USING btree (occurred_at) WHERE (published_at IS NULL);


--
-- Name: ix_outbox_events_org_id_occurred_at; Type: INDEX; Schema: core; Owner: -
--

CREATE INDEX ix_outbox_events_org_id_occurred_at ON core.outbox_events USING btree (org_id, occurred_at);


--
-- Name: uq_idempotency_keys_org_id_scope_key; Type: INDEX; Schema: core; Owner: -
--

CREATE UNIQUE INDEX uq_idempotency_keys_org_id_scope_key ON core.idempotency_keys USING btree (org_id, scope, key);


--
-- Name: ix_skus_attributes; Type: INDEX; Schema: cost; Owner: -
--

CREATE INDEX ix_skus_attributes ON cost.skus USING gin (attributes);


--
-- Name: ix_skus_provider_region; Type: INDEX; Schema: cost; Owner: -
--

CREATE INDEX ix_skus_provider_region ON cost.skus USING btree (provider, region);


--
-- Name: ix_usage_assumptions_org_id; Type: INDEX; Schema: cost; Owner: -
--

CREATE INDEX ix_usage_assumptions_org_id ON cost.usage_assumptions USING btree (org_id);


--
-- Name: uq_price_sources_provider_kind_name; Type: INDEX; Schema: cost; Owner: -
--

CREATE UNIQUE INDEX uq_price_sources_provider_kind_name ON cost.price_sources USING btree (provider, kind, name);


--
-- Name: uq_skus_provider_service_code_region_sku_code_purchase_option; Type: INDEX; Schema: cost; Owner: -
--

CREATE UNIQUE INDEX uq_skus_provider_service_code_region_sku_code_purchase_option ON cost.skus USING btree (provider, service_code, region, sku_code, purchase_option);


--
-- Name: ix_cost_estimates_org_id_architecture_id_created_at; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_cost_estimates_org_id_architecture_id_created_at ON evidence.cost_estimates USING btree (org_id, architecture_id, created_at);


--
-- Name: ix_cost_estimates_version_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_cost_estimates_version_id ON evidence.cost_estimates USING btree (version_id);


--
-- Name: ix_cost_lines_component_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_cost_lines_component_id ON evidence.cost_lines USING btree (component_id);


--
-- Name: ix_cost_lines_org_id_estimate_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_cost_lines_org_id_estimate_id ON evidence.cost_lines USING btree (org_id, estimate_id);


--
-- Name: ix_evidence_org_id_architecture_id_type; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_evidence_org_id_architecture_id_type ON evidence.evidence USING btree (org_id, architecture_id, type);


--
-- Name: ix_evidence_run_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_evidence_run_id ON evidence.evidence USING btree (run_id);


--
-- Name: ix_evidence_targets_org_id_target_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_evidence_targets_org_id_target_id ON evidence.evidence_targets USING btree (org_id, target_id);


--
-- Name: ix_evidence_version_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_evidence_version_id ON evidence.evidence USING btree (version_id);


--
-- Name: ix_finding_waivers_org_id_fingerprint; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_finding_waivers_org_id_fingerprint ON evidence.finding_waivers USING btree (org_id, fingerprint);


--
-- Name: ix_findings_component_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_findings_component_id ON evidence.findings USING btree (component_id);


--
-- Name: ix_findings_connection_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_findings_connection_id ON evidence.findings USING btree (connection_id);


--
-- Name: ix_findings_evidence_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_findings_evidence_id ON evidence.findings USING btree (evidence_id);


--
-- Name: ix_findings_org_id_architecture_id_fingerprint; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_findings_org_id_architecture_id_fingerprint ON evidence.findings USING btree (org_id, architecture_id, fingerprint);


--
-- Name: ix_findings_org_id_architecture_id_orphaned_at; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_findings_org_id_architecture_id_orphaned_at ON evidence.findings USING btree (org_id, architecture_id, orphaned_at);


--
-- Name: ix_findings_org_id_version_id_severity; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_findings_org_id_version_id_severity ON evidence.findings USING btree (org_id, version_id, severity) WHERE ((status)::text = 'open'::text);


--
-- Name: ix_run_steps_org_id_run_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_run_steps_org_id_run_id ON evidence.run_steps USING btree (org_id, run_id);


--
-- Name: ix_runs_org_id_architecture_id_created_at; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_runs_org_id_architecture_id_created_at ON evidence.runs USING btree (org_id, architecture_id, created_at);


--
-- Name: ix_runs_version_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_runs_version_id ON evidence.runs USING btree (version_id);


--
-- Name: ix_runs_workflow_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_runs_workflow_id ON evidence.runs USING btree (workflow_id);


--
-- Name: ix_version_watch_org_id_architecture_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_version_watch_org_id_architecture_id ON evidence.version_watch USING btree (org_id, architecture_id);


--
-- Name: ix_version_watch_scan_pending; Type: INDEX; Schema: evidence; Owner: -
--

CREATE INDEX ix_version_watch_scan_pending ON evidence.version_watch USING btree (scan_pending) WHERE scan_pending;


--
-- Name: uq_evidence_org_id_idempotency_key; Type: INDEX; Schema: evidence; Owner: -
--

CREATE UNIQUE INDEX uq_evidence_org_id_idempotency_key ON evidence.evidence USING btree (org_id, idempotency_key);


--
-- Name: uq_findings_org_id_version_id_fingerprint; Type: INDEX; Schema: evidence; Owner: -
--

CREATE UNIQUE INDEX uq_findings_org_id_version_id_fingerprint ON evidence.findings USING btree (org_id, version_id, fingerprint);


--
-- Name: uq_run_steps_run_id_name_attempt; Type: INDEX; Schema: evidence; Owner: -
--

CREATE UNIQUE INDEX uq_run_steps_run_id_name_attempt ON evidence.run_steps USING btree (run_id, name, attempt);


--
-- Name: uq_scan_policies_org_id_project_id; Type: INDEX; Schema: evidence; Owner: -
--

CREATE UNIQUE INDEX uq_scan_policies_org_id_project_id ON evidence.scan_policies USING btree (org_id, project_id);


--
-- Name: ix_terminal_tickets_org_id_workspace_id_issued_at; Type: INDEX; Schema: execution; Owner: -
--

CREATE INDEX ix_terminal_tickets_org_id_workspace_id_issued_at ON execution.terminal_tickets USING btree (org_id, workspace_id, issued_at);


--
-- Name: ix_workspaces_org_id_architecture_id_created_at; Type: INDEX; Schema: execution; Owner: -
--

CREATE INDEX ix_workspaces_org_id_architecture_id_created_at ON execution.workspaces USING btree (org_id, architecture_id, created_at);


--
-- Name: ix_workspaces_org_id_project_id_created_at; Type: INDEX; Schema: execution; Owner: -
--

CREATE INDEX ix_workspaces_org_id_project_id_created_at ON execution.workspaces USING btree (org_id, project_id, created_at);


--
-- Name: ix_workspaces_org_id_status; Type: INDEX; Schema: execution; Owner: -
--

CREATE INDEX ix_workspaces_org_id_status ON execution.workspaces USING btree (org_id, status);


--
-- Name: uq_terminal_tickets_jti; Type: INDEX; Schema: execution; Owner: -
--

CREATE UNIQUE INDEX uq_terminal_tickets_jti ON execution.terminal_tickets USING btree (jti);


--
-- Name: uq_workspaces_org_id_idempotency_key; Type: INDEX; Schema: execution; Owner: -
--

CREATE UNIQUE INDEX uq_workspaces_org_id_idempotency_key ON execution.workspaces USING btree (org_id, idempotency_key);


--
-- Name: ix_ci_syncs_org_id_repository_id_created_at; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_ci_syncs_org_id_repository_id_created_at ON git.ci_syncs USING btree (org_id, repository_id, created_at);


--
-- Name: ix_ci_syncs_repository_id_commit_sha; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_ci_syncs_repository_id_commit_sha ON git.ci_syncs USING btree (repository_id, commit_sha);


--
-- Name: ix_installations_org_id_status; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_installations_org_id_status ON git.installations USING btree (org_id, status);


--
-- Name: ix_pr_comments_org_id_repository_id_pr_number; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_pr_comments_org_id_repository_id_pr_number ON git.pr_comments USING btree (org_id, repository_id, pr_number);


--
-- Name: ix_pull_requests_ci_sync_id; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_pull_requests_ci_sync_id ON git.pull_requests USING btree (ci_sync_id);


--
-- Name: ix_pull_requests_org_id_repository_id_state; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_pull_requests_org_id_repository_id_state ON git.pull_requests USING btree (org_id, repository_id, state);


--
-- Name: ix_pull_requests_proposal_id; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_pull_requests_proposal_id ON git.pull_requests USING btree (proposal_id);


--
-- Name: ix_repositories_org_id_architecture_id; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_repositories_org_id_architecture_id ON git.repositories USING btree (org_id, architecture_id);


--
-- Name: ix_repositories_org_id_full_name; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_repositories_org_id_full_name ON git.repositories USING btree (org_id, full_name);


--
-- Name: ix_repositories_org_id_project_id; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_repositories_org_id_project_id ON git.repositories USING btree (org_id, project_id);


--
-- Name: ix_webhook_deliveries_org_id_received_at; Type: INDEX; Schema: git; Owner: -
--

CREATE INDEX ix_webhook_deliveries_org_id_received_at ON git.webhook_deliveries USING btree (org_id, received_at);


--
-- Name: uq_installations_provider_external_id; Type: INDEX; Schema: git; Owner: -
--

CREATE UNIQUE INDEX uq_installations_provider_external_id ON git.installations USING btree (provider, external_id);


--
-- Name: uq_pr_comments_repository_id_pr_number; Type: INDEX; Schema: git; Owner: -
--

CREATE UNIQUE INDEX uq_pr_comments_repository_id_pr_number ON git.pr_comments USING btree (repository_id, pr_number);


--
-- Name: uq_pull_requests_repository_id_number; Type: INDEX; Schema: git; Owner: -
--

CREATE UNIQUE INDEX uq_pull_requests_repository_id_number ON git.pull_requests USING btree (repository_id, number);


--
-- Name: uq_repositories_project_id_provider_full_name_root_path; Type: INDEX; Schema: git; Owner: -
--

CREATE UNIQUE INDEX uq_repositories_project_id_provider_full_name_root_path ON git.repositories USING btree (project_id, provider, full_name, root_path);


--
-- Name: uq_webhook_deliveries_provider_delivery_id; Type: INDEX; Schema: git; Owner: -
--

CREATE UNIQUE INDEX uq_webhook_deliveries_provider_delivery_id ON git.webhook_deliveries USING btree (provider, delivery_id);


--
-- Name: ix_api_tokens_org_id_kind; Type: INDEX; Schema: identity; Owner: -
--

CREATE INDEX ix_api_tokens_org_id_kind ON identity.api_tokens USING btree (org_id, kind);


--
-- Name: ix_invitations_org_id_email; Type: INDEX; Schema: identity; Owner: -
--

CREATE INDEX ix_invitations_org_id_email ON identity.invitations USING btree (org_id, email);


--
-- Name: ix_memberships_user_id; Type: INDEX; Schema: identity; Owner: -
--

CREATE INDEX ix_memberships_user_id ON identity.memberships USING btree (user_id);


--
-- Name: uq_api_tokens_token_prefix; Type: INDEX; Schema: identity; Owner: -
--

CREATE UNIQUE INDEX uq_api_tokens_token_prefix ON identity.api_tokens USING btree (token_prefix);


--
-- Name: uq_invitations_token_hash; Type: INDEX; Schema: identity; Owner: -
--

CREATE UNIQUE INDEX uq_invitations_token_hash ON identity.invitations USING btree (token_hash);


--
-- Name: uq_memberships_org_id_user_id; Type: INDEX; Schema: identity; Owner: -
--

CREATE UNIQUE INDEX uq_memberships_org_id_user_id ON identity.memberships USING btree (org_id, user_id);


--
-- Name: uq_organizations_slug; Type: INDEX; Schema: identity; Owner: -
--

CREATE UNIQUE INDEX uq_organizations_slug ON identity.organizations USING btree (slug);


--
-- Name: uq_users_email; Type: INDEX; Schema: identity; Owner: -
--

CREATE UNIQUE INDEX uq_users_email ON identity.users USING btree (email);


--
-- Name: uq_users_external_subject; Type: INDEX; Schema: identity; Owner: -
--

CREATE UNIQUE INDEX uq_users_external_subject ON identity.users USING btree (external_subject);


--
-- Name: ix_layouts_org_id_architecture_id; Type: INDEX; Schema: layout; Owner: -
--

CREATE INDEX ix_layouts_org_id_architecture_id ON layout.layouts USING btree (org_id, architecture_id);


--
-- Name: uq_layouts_architecture_id_view_id_user_id; Type: INDEX; Schema: layout; Owner: -
--

CREATE UNIQUE INDEX uq_layouts_architecture_id_view_id_user_id ON layout.layouts USING btree (architecture_id, view_id, user_id) NULLS NOT DISTINCT;


--
-- Name: ix_architecture_targets_org_id_architecture_id; Type: INDEX; Schema: projects; Owner: -
--

CREATE INDEX ix_architecture_targets_org_id_architecture_id ON projects.architecture_targets USING btree (org_id, architecture_id);


--
-- Name: ix_architectures_org_id_project_id; Type: INDEX; Schema: projects; Owner: -
--

CREATE INDEX ix_architectures_org_id_project_id ON projects.architectures USING btree (org_id, project_id);


--
-- Name: uq_architecture_targets_architecture_id_provider_scope_alias; Type: INDEX; Schema: projects; Owner: -
--

CREATE UNIQUE INDEX uq_architecture_targets_architecture_id_provider_scope_alias ON projects.architecture_targets USING btree (architecture_id, provider, scope_alias);


--
-- Name: uq_architectures_project_id_slug; Type: INDEX; Schema: projects; Owner: -
--

CREATE UNIQUE INDEX uq_architectures_project_id_slug ON projects.architectures USING btree (project_id, slug);


--
-- Name: uq_projects_org_id_slug; Type: INDEX; Schema: projects; Owner: -
--

CREATE UNIQUE INDEX uq_projects_org_id_slug ON projects.projects USING btree (org_id, slug);


--
-- Name: ix_adapter_states_org_id_status; Type: INDEX; Schema: sync; Owner: -
--

CREATE INDEX ix_adapter_states_org_id_status ON sync.adapter_states USING btree (org_id, status);


--
-- Name: ix_quarantine_items_org_id_project_id_status; Type: INDEX; Schema: sync; Owner: -
--

CREATE INDEX ix_quarantine_items_org_id_project_id_status ON sync.quarantine_items USING btree (org_id, project_id, status);


--
-- Name: ix_sync_attempts_idempotency_key; Type: INDEX; Schema: sync; Owner: -
--

CREATE INDEX ix_sync_attempts_idempotency_key ON sync.sync_attempts USING btree (idempotency_key);


--
-- Name: ix_sync_attempts_org_id_project_id_component_started_at; Type: INDEX; Schema: sync; Owner: -
--

CREATE INDEX ix_sync_attempts_org_id_project_id_component_started_at ON sync.sync_attempts USING btree (org_id, project_id, component, started_at);


--
-- Name: uq_adapter_manifests_component_contract_version; Type: INDEX; Schema: sync; Owner: -
--

CREATE UNIQUE INDEX uq_adapter_manifests_component_contract_version ON sync.adapter_manifests USING btree (component, contract_version);


--
-- Name: uq_adapter_states_project_id_component; Type: INDEX; Schema: sync; Owner: -
--

CREATE UNIQUE INDEX uq_adapter_states_project_id_component ON sync.adapter_states USING btree (project_id, component);


--
-- Name: ix_export_jobs_org_id_architecture_id_created_at; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_export_jobs_org_id_architecture_id_created_at ON terraform.export_jobs USING btree (org_id, architecture_id, created_at);


--
-- Name: ix_export_jobs_version_id_target; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_export_jobs_version_id_target ON terraform.export_jobs USING btree (version_id, target);


--
-- Name: ix_file_ownership_org_id_architecture_id; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_file_ownership_org_id_architecture_id ON terraform.file_ownership USING btree (org_id, architecture_id);


--
-- Name: ix_import_jobs_architecture_id_commit_sha; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_import_jobs_architecture_id_commit_sha ON terraform.import_jobs USING btree (architecture_id, commit_sha);


--
-- Name: ix_import_jobs_org_id_architecture_id_created_at; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_import_jobs_org_id_architecture_id_created_at ON terraform.import_jobs USING btree (org_id, architecture_id, created_at);


--
-- Name: ix_plans_architecture_id_status; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_plans_architecture_id_status ON terraform.plans USING btree (architecture_id, status);


--
-- Name: ix_plans_org_id_architecture_id_created_at; Type: INDEX; Schema: terraform; Owner: -
--

CREATE INDEX ix_plans_org_id_architecture_id_created_at ON terraform.plans USING btree (org_id, architecture_id, created_at);


--
-- Name: uq_file_ownership_architecture_id_path; Type: INDEX; Schema: terraform; Owner: -
--

CREATE UNIQUE INDEX uq_file_ownership_architecture_id_path ON terraform.file_ownership USING btree (architecture_id, path);


--
-- Name: uq_import_jobs_org_id_idempotency_key; Type: INDEX; Schema: terraform; Owner: -
--

CREATE UNIQUE INDEX uq_import_jobs_org_id_idempotency_key ON terraform.import_jobs USING btree (org_id, idempotency_key);


--
-- Name: ix_share_links_org_id_version_id; Type: INDEX; Schema: versions; Owner: -
--

CREATE INDEX ix_share_links_org_id_version_id ON versions.share_links USING btree (org_id, version_id);


--
-- Name: ix_version_evidence_org_id_evidence_id; Type: INDEX; Schema: versions; Owner: -
--

CREATE INDEX ix_version_evidence_org_id_evidence_id ON versions.version_evidence USING btree (org_id, evidence_id);


--
-- Name: ix_versions_architecture_id_graph_hash; Type: INDEX; Schema: versions; Owner: -
--

CREATE INDEX ix_versions_architecture_id_graph_hash ON versions.versions USING btree (architecture_id, graph_hash);


--
-- Name: ix_versions_architecture_id_source_commit; Type: INDEX; Schema: versions; Owner: -
--

CREATE INDEX ix_versions_architecture_id_source_commit ON versions.versions USING btree (architecture_id, source_commit);


--
-- Name: ix_versions_created_at; Type: INDEX; Schema: versions; Owner: -
--

CREATE INDEX ix_versions_created_at ON versions.versions USING btree (created_at);


--
-- Name: ix_versions_org_id_architecture_id; Type: INDEX; Schema: versions; Owner: -
--

CREATE INDEX ix_versions_org_id_architecture_id ON versions.versions USING btree (org_id, architecture_id);


--
-- Name: uq_share_links_token_hash; Type: INDEX; Schema: versions; Owner: -
--

CREATE UNIQUE INDEX uq_share_links_token_hash ON versions.share_links USING btree (token_hash);


--
-- Name: uq_versions_architecture_id_seq; Type: INDEX; Schema: versions; Owner: -
--

CREATE UNIQUE INDEX uq_versions_architecture_id_seq ON versions.versions USING btree (architecture_id, seq);


--
-- Name: ix_change_sets_architecture_id_base_revision; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_change_sets_architecture_id_base_revision ON warehouse.change_sets USING btree (architecture_id, base_revision);


--
-- Name: ix_change_sets_org_id_architecture_id_status; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_change_sets_org_id_architecture_id_status ON warehouse.change_sets USING btree (org_id, architecture_id, status);


--
-- Name: ix_component_revisions_org_id_subject_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_component_revisions_org_id_subject_id ON warehouse.component_revisions USING btree (org_id, subject_id);


--
-- Name: ix_components_architecture_id_owned_by_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_components_architecture_id_owned_by_id ON warehouse.components USING btree (architecture_id, owned_by_id);


--
-- Name: ix_components_architecture_id_parent_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_components_architecture_id_parent_id ON warehouse.components USING btree (architecture_id, parent_id);


--
-- Name: ix_components_org_id_architecture_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_components_org_id_architecture_id ON warehouse.components USING btree (org_id, architecture_id);


--
-- Name: ix_components_org_id_canonical_kind_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_components_org_id_canonical_kind_id ON warehouse.components USING btree (org_id, canonical_kind_id);


--
-- Name: ix_components_org_id_resource_type_key; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_components_org_id_resource_type_key ON warehouse.components USING btree (org_id, resource_type_key);


--
-- Name: ix_conflicts_change_set_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_conflicts_change_set_id ON warehouse.conflicts USING btree (change_set_id);


--
-- Name: ix_conflicts_org_id_architecture_id_status; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_conflicts_org_id_architecture_id_status ON warehouse.conflicts USING btree (org_id, architecture_id, status);


--
-- Name: ix_conflicts_subject_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_conflicts_subject_id ON warehouse.conflicts USING btree (subject_id);


--
-- Name: ix_connection_revisions_org_id_subject_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_connection_revisions_org_id_subject_id ON warehouse.connection_revisions USING btree (org_id, subject_id);


--
-- Name: ix_connections_architecture_id_from_component_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_connections_architecture_id_from_component_id ON warehouse.connections USING btree (architecture_id, from_component_id);


--
-- Name: ix_connections_architecture_id_to_component_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_connections_architecture_id_to_component_id ON warehouse.connections USING btree (architecture_id, to_component_id);


--
-- Name: ix_connections_org_id_architecture_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_connections_org_id_architecture_id ON warehouse.connections USING btree (org_id, architecture_id);


--
-- Name: ix_graph_heads_org_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_graph_heads_org_id ON warehouse.graph_heads USING btree (org_id);


--
-- Name: ix_proposals_org_id_architecture_id_status; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_proposals_org_id_architecture_id_status ON warehouse.proposals USING btree (org_id, architecture_id, status);


--
-- Name: ix_provenance_change_set_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_provenance_change_set_id ON warehouse.provenance USING btree (change_set_id);


--
-- Name: ix_provenance_org_id_architecture_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_provenance_org_id_architecture_id ON warehouse.provenance USING btree (org_id, architecture_id);


--
-- Name: ix_revisions_change_set_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_revisions_change_set_id ON warehouse.revisions USING btree (change_set_id);


--
-- Name: ix_revisions_org_id_architecture_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE INDEX ix_revisions_org_id_architecture_id ON warehouse.revisions USING btree (org_id, architecture_id);


--
-- Name: uq_change_sets_org_id_idempotency_key; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE UNIQUE INDEX uq_change_sets_org_id_idempotency_key ON warehouse.change_sets USING btree (org_id, idempotency_key);


--
-- Name: uq_component_revisions_architecture_id_content_hash; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE UNIQUE INDEX uq_component_revisions_architecture_id_content_hash ON warehouse.component_revisions USING btree (architecture_id, content_hash);


--
-- Name: uq_components_architecture_id_handle; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE UNIQUE INDEX uq_components_architecture_id_handle ON warehouse.components USING btree (architecture_id, handle) WHERE (deleted_at IS NULL);


--
-- Name: uq_connection_revisions_architecture_id_content_hash; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE UNIQUE INDEX uq_connection_revisions_architecture_id_content_hash ON warehouse.connection_revisions USING btree (architecture_id, content_hash);


--
-- Name: uq_proposals_change_set_id; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE UNIQUE INDEX uq_proposals_change_set_id ON warehouse.proposals USING btree (change_set_id);


--
-- Name: uq_provenance_subject_id_path; Type: INDEX; Schema: warehouse; Owner: -
--

CREATE UNIQUE INDEX uq_provenance_subject_id_path ON warehouse.provenance USING btree (subject_id, path);


--
-- PostgreSQL database dump complete
--


