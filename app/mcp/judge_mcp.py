"""MCP server: judge.select_winner for the tournament executor (P-23).

Mirrors ``app/mcp/oriahs_mcp.py``: the official ``mcp`` SDK ``Server``
registers one tool, ``judge.select_winner``, and the compose path uses the
same HTTP facade contract (``GET /health``, ``GET /tools``, ``POST /call``)
as every other MCP server in this repo. ``--stdio`` runs the classic MCP
transport for external clients.

The judge model is resolved through the single LLM seam (``get_llm``); no
model id is hardcoded here. The same :func:`select_winner` coroutine backs
both transports and the in-process fallback used when ``JUDGE_MCP_ENABLED``
is off.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from langchain_core.messages import HumanMessage
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequest,
    CallToolResult,
    ListToolsResult,
    TextContent,
    Tool,
)
from pydantic import BaseModel

from app.core.config import get_settings
from app.core.cost_tracker import price_usd
from app.core.llm.factory import get_llm
from app.core.observability.metrics import MCPMetricsContext
from app.core.observability.propagation import (
    inbound_trace_context,
    inject_trace_headers,
)
from app.core.observability.spans import emit_mcp_span, timed_span
from app.core.workflow.prompts import JUDGE_PROMPT

logger = logging.getLogger(__name__)

TOOL_NAME = "judge.select_winner"


@dataclass
class JudgeConfig:
    """Runtime config for the judge server (empty model = Settings default)."""

    model: str = ""
    timeout: float = 10.0


def _parse_json(text: str) -> dict[str, Any]:
    """Parse one JSON object, tolerating fences and leading prose."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("```", 2)[1]
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start >= 0 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        parsed = json.loads(cleaned)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _response_text(response: Any) -> str:
    content = getattr(response, "content", response)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif hasattr(block, "text"):
                parts.append(str(block.text))
        return "\n".join(parts)
    return str(content)


def _usage(response: Any) -> tuple[int, int]:
    usage = getattr(response, "usage_metadata", None) or {}
    if hasattr(usage, "get"):
        raw_in, raw_out = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    else:
        raw_in = getattr(usage, "input_tokens", 0)
        raw_out = getattr(usage, "output_tokens", 0)
    try:
        return int(raw_in or 0), int(raw_out or 0)
    except (TypeError, ValueError):
        return 0, 0


def _candidate_text(candidate: Any) -> str:
    """Render one candidate for the judge prompt."""
    if isinstance(candidate, str):
        return candidate
    if isinstance(candidate, dict):
        for key in ("diff", "output", "message", "text"):
            value = candidate.get(key)
            if isinstance(value, str) and value:
                return value
    diff = getattr(candidate, "diff", None)
    if isinstance(diff, str) and diff:
        return diff
    try:
        return json.dumps(candidate, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(candidate)


async def select_winner(
    plan: Any,
    criteria: list[str],
    candidates: list[Any],
    *,
    config: JudgeConfig | None = None,
    model: str | None = None,
) -> int:
    """Pick the best candidate index (``-1`` = none passes).

    Emits the ``judge.call`` span with ``judge.model`` / ``judge.cost`` on
    every path, including model failures (fail-closed: no winner).
    """
    settings = get_settings()
    alias = model or (config.model if config else "") or settings.tournament_judge_model
    plan_text = plan.to_dict() if hasattr(plan, "to_dict") else str(plan)
    rendered = "\n".join(
        f"[{idx}] {_candidate_text(candidate)[:8000]}"
        for idx, candidate in enumerate(candidates)
    )
    prompt = JUDGE_PROMPT.format(
        task=str(getattr(plan, "steps", [""])[0])
        if getattr(plan, "steps", None)
        else "",
        plan=plan_text,
        criteria="\n".join(f"- {criterion}" for criterion in criteria),
        candidates=rendered or "(no candidates)",
    )
    with timed_span(
        span_type="judge.call",
        name="judge.call",
        attributes={
            "judge.model": alias,
            "judge.candidates": len(candidates),
            "tournament.n": len(candidates),
        },
    ) as span:
        winner_idx = -1
        try:
            response = await get_llm(model=alias).ainvoke(
                [HumanMessage(content=prompt)]
            )
            data = _parse_json(_response_text(response))
            raw = data.get("winner_idx", -1)
            winner_idx = int(raw)
            if not 0 <= winner_idx < len(candidates):
                winner_idx = -1
            input_tokens, output_tokens = _usage(response)
            span["tokens.input"] = input_tokens
            span["tokens.output"] = output_tokens
            span["judge.cost"] = price_usd(alias, input_tokens, output_tokens)
            span["judge.winner_idx"] = winner_idx
        except Exception as exc:
            logger.warning("judge model failed (P-23): %s", exc)
            span["error"] = str(exc)
            span["judge.winner_idx"] = -1
        return winner_idx


class JudgeMCPServer:
    """MCP server exposing the judge tool over both transports."""

    def __init__(self, config: JudgeConfig | None = None):
        self.config = config or JudgeConfig()
        self.server = Server("judge-mcp")
        self.server.list_tools()(self.list_tools)
        self.server.call_tool()(self.call_tool)

    async def list_tools(self) -> ListToolsResult:
        """Describe the single ``judge.select_winner`` tool."""
        return ListToolsResult(
            tools=[
                Tool(
                    name=TOOL_NAME,
                    description=(
                        "Select the best candidate for a plan by its success "
                        "criteria; returns a 0-based winner_idx (-1 = none)."
                    ),
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "plan": {
                                "type": "object",
                                "description": "Plan with steps/criteria/tier",
                            },
                            "criteria": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Success criteria to judge by",
                            },
                            "candidates": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Candidate execution diffs",
                            },
                        },
                        "required": ["plan", "criteria", "candidates"],
                    },
                )
            ]
        )

    async def call_tool(self, request: CallToolRequest) -> CallToolResult:
        """Dispatch one tool call, converting failures to ``isError`` results."""
        try:
            if request.params.name != TOOL_NAME:
                raise ValueError(f"Unknown tool: {request.params.name}")
            arguments = request.params.arguments or {}
            winner_idx = await select_winner(
                arguments.get("plan", {}),
                list(arguments.get("criteria") or []),
                list(arguments.get("candidates") or []),
                config=self.config,
            )
            return CallToolResult(
                content=[
                    TextContent(
                        type="text",
                        text=json.dumps({"winner_idx": winner_idx}, ensure_ascii=False),
                    )
                ]
            )
        except Exception as exc:
            logger.error("judge tool %r failed: %s", request.params.name, exc)
            return CallToolResult(
                content=[TextContent(type="text", text=f"Error: {exc}")],
                isError=True,
            )


async def run_server(config: JudgeConfig) -> None:
    """Run the judge MCP server over the stdio transport."""
    server = JudgeMCPServer(config)
    async with stdio_server() as (read_stream, write_stream):
        await server.server.run(read_stream, write_stream)


class CallPayload(BaseModel):
    """Body of ``POST /call`` — the shape ``app/mcp/client.py`` posts."""

    name: str
    arguments: dict[str, Any] = {}


def create_http_app(config: JudgeConfig | None = None) -> FastAPI:
    """HTTP facade matching the other MCP servers' REST contract."""
    server = JudgeMCPServer(config)
    app = FastAPI(title="judge-mcp", version="1.0.0")

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/tools")
    async def list_tools_http() -> dict[str, Any]:
        result = await server.list_tools()
        return {"tools": [tool.model_dump() for tool in result.tools]}

    @app.post("/call")
    async def call_tool_http(
        payload: CallPayload, http_request: Request
    ) -> dict[str, Any]:
        with inbound_trace_context(dict(http_request.headers)):
            request = CallToolRequest(
                params={"name": payload.name, "arguments": payload.arguments}
            )
            result = await server.call_tool(request)
            if result.isError:
                detail = (
                    " | ".join(
                        getattr(block, "text", str(block)) for block in result.content
                    )
                    or f"tool {payload.name!r} failed"
                )
                raise HTTPException(status_code=502, detail=detail)
            content: list[Any] = []
            for block in result.content:
                text = getattr(block, "text", None)
                if text is None:
                    content.append(block.model_dump())
                    continue
                try:
                    content.append(json.loads(text))
                except (json.JSONDecodeError, TypeError):
                    content.append(text)
            return {"content": content}

    return app


async def select_winner_via_mcp(
    plan: Any,
    criteria: list[str],
    candidates: list[Any],
    *,
    url: str | None = None,
    timeout: float = 10.0,
) -> int:
    """Call ``judge.select_winner`` through the judge-mcp HTTP facade."""
    settings = get_settings()
    base_url = (url or settings.judge_mcp_url).rstrip("/")
    context = MCPMetricsContext(TOOL_NAME, base_url)
    winner_idx: int | None = None
    try:
        with context:
            async with httpx.AsyncClient(base_url=base_url, timeout=timeout) as client:
                response = await client.post(
                    "/call",
                    json={
                        "name": TOOL_NAME,
                        "arguments": {
                            "plan": (
                                plan.to_dict()
                                if hasattr(plan, "to_dict")
                                else str(plan)
                            ),
                            "criteria": list(criteria),
                            "candidates": [_candidate_text(c) for c in candidates],
                        },
                    },
                    headers=inject_trace_headers(),
                )
                response.raise_for_status()
                content = response.json().get("content", [])
            for block in content:
                if isinstance(block, dict) and "winner_idx" in block:
                    winner_idx = int(block["winner_idx"])
                    break
            if winner_idx is None:
                raise ValueError("judge-mcp returned no winner_idx")
        return winner_idx
    finally:
        emit_mcp_span(
            TOOL_NAME,
            base_url,
            status=context.status,
            error=context.error,
        )


def _build_config() -> JudgeConfig:
    """Build the server config from the single effective Settings source."""
    settings = get_settings()
    return JudgeConfig(model=settings.tournament_judge_model)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m app.mcp.judge_mcp",
        description=(
            "judge-mcp server: HTTP facade by default, --stdio for classic MCP clients."
        ),
    )
    parser.add_argument(
        "--stdio",
        action="store_true",
        help="run the MCP stdio transport instead of HTTP",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address")
    parser.add_argument("--port", type=int, default=8766, help="HTTP port")
    args = parser.parse_args()

    config = _build_config()
    if args.stdio:

        async def _stdio_main() -> None:
            try:
                await run_server(config)
            except KeyboardInterrupt:
                print("Shutting down judge-mcp server...")

        asyncio.run(_stdio_main())
    else:
        import uvicorn

        uvicorn.run(create_http_app(config), host=args.host, port=args.port)


__all__ = [
    "JudgeConfig",
    "JudgeMCPServer",
    "TOOL_NAME",
    "create_http_app",
    "run_server",
    "select_winner",
    "select_winner_via_mcp",
]
