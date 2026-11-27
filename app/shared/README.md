# `app/shared/` — base primitives

Small, dependency-free building blocks shared by modules:

| File | Intended contents | Status |
| --- | --- | --- |
| `entity.py` | Base entity/aggregate-root identity and equality semantics | stub |
| `value_object.py` | Immutable value-object base | stub |
| `result.py` | `Result` type for explicit success/failure use-case outcomes | stub |
| `pagination.py` | Cursor pagination primitives | stub |

`app/shared` is **not** a second `app/core`:

- `app/core` holds infrastructure (settings, DB, Redis, Temporal, logging, errors).
- `app/shared` holds tiny language-level primitives with **no I/O and no business rules**.

Both are shared kernels and must not import `app.modules.*`.

> **Status:** the files contain only docstrings. Nothing imports them yet. Do not treat them as
> a stable API until the first real implementation lands.

## Rules

1. **No business logic.** No component, change set, version or evidence concepts.
2. **No infrastructure.** No SQLAlchemy, FastAPI, Temporal, Redis, S3, HTTP or logging.
3. **No module imports.** Shared cannot depend on its consumers.
4. **Keep it tiny.** If a primitive is used by one module, put it in that module. Add it here
   only when at least two modules need the exact same semantics and it does not create a
   coupling.
5. **Type-safe and `mypy --strict` clean.** Generic bases must preserve types for subclasses.

## Intended semantics

### `entity.py`

Planned:

```python
@dataclass(frozen=True, slots=True)
class EntityId:
    value: str


class Entity(Generic[IdT]):
    id: IdT

    def __eq__(self, other: object) -> bool: ...  # identity, not attributes
    def __hash__(self) -> int: ...
```

- Identity equality (two entities with the same ID are the same entity), not structural.
- Entities are mutable only through methods that enforce invariants; value objects are frozen.
- Avoid an ORM base here; persistence belongs in `infrastructure`.

### `value_object.py`

Planned immutable base with structural equality. Prefer explicit `@dataclass(frozen=True,
slots=True)` per value object; a base class is only worth it for shared validation helpers.

### `result.py`

Planned explicit outcome type for application services that need expected failure handling
without exceptions:

```python
@dataclass(frozen=True, slots=True)
class Ok(Generic[T]):
    value: T


@dataclass(frozen=True, slots=True)
class Err(Generic[E]):
    error: E


Result = Ok[T] | Err[E]
```

Guidance:

- **Expected business failures** may use `Result` when the caller must branch (e.g. validation
  with multiple issues). **Unexpected/exceptional failures** raise `OctopodaError` and are
  mapped at the API edge. Do not mix both styles in one use case.
- A `Result` must not carry HTTP status codes or Pydantic models.

### `pagination.py`

Planned:

```python
@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    data: Sequence[T]
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True)
class Cursor:
    value: str

    def encode(self) -> str: ...
    @classmethod
    def decode(cls, raw: str) -> "Cursor": ...
```

- Cursor pagination for list endpoints (`?limit=50&cursor=...`).
- Opaque, signed/tamper-resistant cursors when they encode ordering keys.
- Stable ordering by `(created_at, id)`; never offset pagination for changing collections.

## When to add something here

Ask:

1. Is it free of business meaning?
2. Is it used by **at least two** modules?
3. Would moving it to one module create an artificial dependency?
4. Can it stay stable for a long time?

If all four are yes, add it with tests. Otherwise keep it local.

## Related

- [Application shell](../README.md)
- [Shared kernel](../core/README.md)
- [Module contract](../modules/README.md)
- [Contributing](../../docs/contributing.md)
