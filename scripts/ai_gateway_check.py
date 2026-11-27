"""Smoke-test the Cloudflare AI Gateway (read-only; sends one tiny prompt per endpoint).

    uv run python -m scripts.ai_gateway_check
    uv run python -m scripts.ai_gateway_check --model openai/gpt-4.1-mini --endpoint chat
    uv run python -m scripts.ai_gateway_check --endpoint compat --model dynamic/my-route \
        --prompt "Write Terraform for a private S3 bucket"

Endpoints (account-scoped, routed via the ``cf-aig-gateway-id`` header):
- ``run``:  Universal  ``POST /accounts/{id}/ai/run``               body ``{model, input: {...}}``
- ``chat``: OpenAI     ``POST /accounts/{id}/ai/v1/chat/completions`` body ``{model, messages}``
- ``compat``: OpenAI SDK base URL ``https://gateway.ai.cloudflare.com/v1/{id}/{gateway}/compat``
  (``/chat/completions``); model is ``{provider}/{model}`` or ``dynamic/{route-name}``

Uses ACCOUNT_ID, CLOUDFLARE_API_TOKEN and CLOUDFLARE_GATEWAY_ID from settings; never prints secrets.
Exit code 0 only if every selected endpoint answered.
"""

import argparse
import json
import sys
import time
from typing import Any

import httpx

from app.core.config import get_settings

API = "https://api.cloudflare.com/client/v4"
GATEWAY = "https://gateway.ai.cloudflare.com/v1"
PROMPT = "Reply with exactly: pong"


def _requests(
    account: str, gateway: str, model: str, max_tokens: int, prompt: str
) -> dict[str, tuple[str, dict[str, Any]]]:
    messages = [{"role": "user", "content": prompt}]
    chat_body = {"model": model, "messages": messages, "max_tokens": max_tokens}
    return {
        "run": (
            f"{API}/accounts/{account}/ai/run",
            {"model": model, "input": {"messages": messages, "max_tokens": max_tokens}},
        ),
        "chat": (f"{API}/accounts/{account}/ai/v1/chat/completions", chat_body),
        "compat": (f"{GATEWAY}/{account}/{gateway}/compat/chat/completions", chat_body),
    }


def _extract_text(body: Any) -> str | None:
    """Best-effort: pull the reply text out of either response shape."""
    if not isinstance(body, dict):
        return None
    result = body.get("result", body)
    if isinstance(result, dict):
        for key in ("response", "output_text", "text"):
            if isinstance(result.get(key), str):
                return result[key]
        choices = result.get("choices")
        if choices and isinstance(choices, list):
            return (choices[0].get("message") or {}).get("content")
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", default="openai/gpt-4.1-mini")
    parser.add_argument("--endpoint", choices=["run", "chat", "compat", "all"], default="all")
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--prompt", default=PROMPT, help="custom prompt (reply printed in full)")
    parser.add_argument("--verbose", action="store_true", help="print full JSON responses")
    args = parser.parse_args()

    s = get_settings()
    missing = [
        name
        for name, value in (
            ("ACCOUNT_ID", s.cloudflare_account_id),
            ("CLOUDFLARE_API_TOKEN", s.cloudflare_api_token),
            ("CLOUDFLARE_GATEWAY_ID", s.cloudflare_gateway_id),
        )
        if not value
    ]
    if missing:
        print(f"missing settings: {', '.join(missing)}", file=sys.stderr)
        return 2

    headers = {
        "Authorization": f"Bearer {s.cloudflare_api_token.get_secret_value()}",  # type: ignore[union-attr]
        "cf-aig-gateway-id": s.cloudflare_gateway_id,
        "Content-Type": "application/json",
    }
    selected = ["run", "chat", "compat"] if args.endpoint == "all" else [args.endpoint]
    print(f"gateway={s.cloudflare_gateway_id} model={args.model}")

    ok = True
    requests = _requests(
        s.cloudflare_account_id,  # type: ignore[arg-type]
        s.cloudflare_gateway_id,  # type: ignore[arg-type]
        args.model,
        args.max_tokens,
        args.prompt,
    )
    with httpx.Client(headers=headers, timeout=60) as client:
        for name, (path, body) in requests.items():
            if name not in selected:
                continue
            started = time.perf_counter()
            try:
                response = client.post(path, json=body)
            except httpx.HTTPError as exc:
                print(f"[{name}] FAIL transport error: {exc}")
                ok = False
                continue
            ms = (time.perf_counter() - started) * 1000
            try:
                payload = response.json()
            except ValueError:
                payload = response.text
            text = _extract_text(payload)
            passed = response.is_success and text is not None
            ok &= passed
            status = "OK  " if passed else "FAIL"
            log_id = response.headers.get("cf-aig-log-id", "-")
            custom = args.prompt != PROMPT
            shown = "" if custom else f" reply={text!r}"
            print(f"[{name}] {status} {response.status_code} {ms:.0f}ms log_id={log_id}{shown}")
            if custom and text:
                print(text, end="\n\n")
            if args.verbose or not passed:
                print(json.dumps(payload, indent=2) if isinstance(payload, dict) else payload)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
