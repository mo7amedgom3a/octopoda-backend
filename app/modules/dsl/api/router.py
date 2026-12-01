"""FastAPI routes for the ``.octo`` DSL: parse, format, compile, print, language spec.

Nothing here writes. ``compile`` returns change-set ops the client submits through the warehouse
(``POST /architectures/{a}/change-sets`` with ``source.component = "dsl"``). Diagnostics are
always a 200 body; only auth, tenancy and the size limit are errors.
"""

import hashlib
from typing import Any

from fastapi import APIRouter, Header, Response
from fastapi.responses import PlainTextResponse

from app.api.deps import ArchitectureContext, DslServiceDep, PrincipalDep
from app.core.errors import NotFoundError
from app.core.ids import IdPrefix, decode
from app.modules.dsl.api import schemas
from app.modules.dsl.application.policy import ERROR_NOT_FOUND, require_read

router = APIRouter(tags=["dsl"])


@router.post(
    "/dsl/parse",
    response_model=schemas.ParseOut,
    response_model_by_alias=True,
    summary="Parse .octo text: outline + syntax/catalog diagnostics (no graph, no writes)",
)
async def parse_text(
    body: schemas.ParseIn, _principal: PrincipalDep, service: DslServiceDep
) -> schemas.ParseOut:
    return schemas.ParseOut.of(await service.parse(body.text, architecture_name=body.architecture_name))


@router.post(
    "/dsl/format",
    response_model=schemas.FormatOut,
    response_model_by_alias=True,
    summary="Canonical formatting of .octo text (invalid text is returned unchanged)",
)
async def format_text(
    body: schemas.FormatIn, _principal: PrincipalDep, service: DslServiceDep
) -> schemas.FormatOut:
    return schemas.FormatOut.of(await service.format(body.text))


@router.get(
    "/dsl/language",
    summary="The .octo language spec for the editor (kinds, keys, intents, Monarch tokenizer)",
)
async def language(_principal: PrincipalDep, service: DslServiceDep) -> dict[str, Any]:
    return await service.language()


@router.post(
    "/architectures/{architecture}/dsl/compile",
    response_model=schemas.CompileOut,
    response_model_by_alias=True,
    summary="Compile .octo text against the head graph into change-set ops (never applies)",
)
async def compile_text(
    ctx: ArchitectureContext, body: schemas.CompileIn, service: DslServiceDep
) -> schemas.CompileOut:
    require_read(ctx.actor)
    result = await service.compile(
        ctx.project.org_id,
        ctx.architecture.id,
        body.text,
        renames=body.renames,
        architecture_name=ctx.architecture.slug,
    )
    return schemas.CompileOut.of(result)


@router.get(
    "/architectures/{architecture}/dsl",
    response_model=schemas.DslTextOut,
    response_model_by_alias=True,
    summary="The head graph as canonical .octo text (ETag = text hash)",
)
async def head_text(
    ctx: ArchitectureContext,
    service: DslServiceDep,
    response: Response,
    if_none_match: str | None = Header(default=None, alias="If-None-Match"),
) -> schemas.DslTextOut | Response:
    require_read(ctx.actor)
    printed = await service.print_head(
        ctx.project.org_id, ctx.architecture.id, architecture_name=ctx.architecture.slug
    )
    etag = _etag(printed.text, printed.revision)
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response.headers["ETag"] = etag
    return schemas.DslTextOut(
        architecture=ctx.architecture.slug, revision=printed.revision or 0, text=printed.text
    )


@router.get(
    "/architectures/{architecture}/versions/{version}/dsl",
    response_class=PlainTextResponse,
    summary="A version as canonical .octo text (text/plain)",
)
async def version_text(ctx: ArchitectureContext, version: str, service: DslServiceDep) -> PlainTextResponse:
    require_read(ctx.actor)
    try:
        version_id = decode(version, IdPrefix.VERSION)
    except ValueError as exc:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND) from exc
    printed = await service.print_version(
        ctx.project.org_id,
        ctx.architecture.id,
        version_id,
        architecture_name=ctx.architecture.slug,
    )
    if printed is None:
        raise NotFoundError("Version not found", code=ERROR_NOT_FOUND)
    return PlainTextResponse(
        printed.text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="{ctx.architecture.slug}.octo"'},
    )


def _etag(text: str, revision: int | None) -> str:
    digest = hashlib.sha256(f"{revision}:{text}".encode()).hexdigest()[:32]
    return f'"{digest}"'
