"""Run-scoped MCP tools. Only configured runs import the optional SDK or open transports.

The agent (and its interrupt handling) stays on the main thread. The SDK's async clients live on an
AnyIO portal: each connection's transport, handshake, and teardown run in the same async task.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from contextlib import AbstractContextManager, AsyncExitStack, ExitStack, asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, AsyncIterator, Iterator

from . import __version__
from .config import MCP_TIMEOUT_S

if TYPE_CHECKING:
    from anyio.from_thread import BlockingPortal
    from mcp import Client
    from mcp.types import CallToolResult


CLOSE_TIMEOUT = 5
logger = logging.getLogger(__name__)


class MCPError(Exception):
    pass


def _expand(value: str) -> str:
    def lookup(match: re.Match[str]) -> str:
        key = match[1]
        if key not in os.environ:
            raise MCPError(f"environment variable {key} is not set")
        return os.environ[key]
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lookup, value)


def tool_name(server: str, original: str) -> str:
    """Stable across sessions and discovery order, including for non-provider-safe MCP names."""
    name = f"mcp__{server}__{original}"
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) and "__" not in server and not server.endswith("_"):
        return name
    identity = json.dumps([server, original]).encode()
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)[:51] + "_" + hashlib.sha256(identity).hexdigest()[:12]


def _diagnostic(exc: Exception) -> str:
    # Task groups may wrap the actual initialization/connection error. Do not stringify transport
    # exceptions containing request URLs, headers, or validation errors with the full input attached.
    from mcp import MCPError as ProtocolError
    while getattr(exc, "exceptions", ()):
        exc = exc.exceptions[0]
    if isinstance(exc, (MCPError, ProtocolError)):
        return str(exc)[:800]
    if isinstance(exc, TimeoutError):
        return "timed out"
    if isinstance(exc, OSError):
        return exc.strerror or type(exc).__name__
    return type(exc).__name__


@dataclass
class Tool:
    server: str
    original: str
    definition: dict[str, Any]
    client: Client
    timeout: int


async def _list_tools(client: Client, name: str, timeout: int) -> list[Tool]:
    if client.server_capabilities.tools is None:
        return []
    tools: list[Tool] = []
    cursor = None
    seen = set()
    for _ in range(1000):
        page = await client.list_tools(cursor=cursor)
        for entry in page.tools:
            if not entry.name or entry.input_schema.get("type") != "object":
                raise MCPError("invalid tool name or non-object inputSchema")
            definition = {"type": "function", "function": {
                "name": tool_name(name, entry.name), "description": entry.description or entry.name,
                "parameters": entry.input_schema,
            }}
            tools.append(Tool(name, entry.name, definition, client, timeout))
        cursor = page.next_cursor
        if cursor is None:
            break
        if cursor in seen:
            raise MCPError("tools/list repeated a pagination cursor")
        seen.add(cursor)
    else:
        raise MCPError("tools/list exceeded 1000 pages")
    return tools


@asynccontextmanager
async def _server(name: str, spec: dict[str, Any], workdir: Path) -> AsyncIterator[list[Tool]]:
    import anyio
    from mcp import Client, Implementation, StdioServerParameters

    timeout = spec.get("timeout_s", MCP_TIMEOUT_S)
    # One deadline for the entire handshake + discovery (not reset by each page).
    with anyio.fail_after(timeout) as deadline:
        async with AsyncExitStack() as stack:
            if "command" in spec:
                env = {k: _expand(v) for k, v in spec.get("env", {}).items()}
                transport = StdioServerParameters(command=spec["command"], args=spec.get("args", []), env=env,
                                                  cwd=workdir)
            else:
                import httpx2
                from mcp.client.streamable_http import streamable_http_client
                headers = {k: _expand(v) for k, v in spec.get("headers", {}).items()}
                if any(re.search(r"[\r\n\x00]", v) for v in headers.values()):
                    raise MCPError("invalid control character in an HTTP header")
                http = await stack.enter_async_context(httpx2.AsyncClient(headers=headers, timeout=timeout))
                transport = streamable_http_client(spec["url"], http_client=http)
            client = await stack.enter_async_context(Client(transport, client_info=Implementation(
                name="freeloop", version=__version__), cache=None))
            tools = await _list_tools(client, name, timeout)
            deadline.deadline = float("inf")  # Keep the connection, not the discovery deadline, for the run.
            try:
                yield tools
            finally:
                # In particular don't wait timeout_s (possibly hours) for an HTTP session DELETE on abort.
                deadline.deadline = anyio.current_time() + CLOSE_TIMEOUT


def _render(result: CallToolResult, path: Path) -> str:
    """Text goes to the transcript; keep binary data recoverable, not thousands of base64 tokens."""
    parts = []
    for index, block in enumerate(result.content):
        if block.type == "text":
            parts.append(block.text)
            continue
        data = block.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"meta"})
        resource = data.get("resource", {})
        resource.pop("_meta", None)
        if "data" in data or "blob" in resource:
            artifact = path.with_suffix(f".block{index}.json")
            artifact.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            parts.append(f"[{block.type}: {data.get('mimeType') or resource.get('mimeType', 'binary')}; "
                         f"full content block: {artifact}]")
        else:
            parts.append(json.dumps(data, ensure_ascii=False))
    if "structured_content" in result.model_fields_set:
        structured = json.dumps(result.structured_content, ensure_ascii=False)
        if structured not in parts:  # Servers often also send the same JSON as a backwards-compatible text block.
            parts.append(structured)
    return "\n".join(parts)


class Registry(dict[str, Tool]):
    def __init__(self, portal: BlockingPortal) -> None:
        super().__init__()
        self.portal = portal

    def call(self, alias: str, args: dict[str, Any], path: Path) -> tuple[str, bool]:
        import anyio
        tool = self[alias]

        async def invoke() -> CallToolResult:
            with anyio.fail_after(tool.timeout):
                return await tool.client.call_tool(tool.original, args)

        future = self.portal.start_task_soon(invoke)
        try:
            result = future.result()
            return _render(result, path), result.is_error
        except Exception as exc:
            return f"{alias}: {_diagnostic(exc)}", True
        finally:
            future.cancel()  # interrupts: cancel the pending request before tearing down the transport


@contextmanager
def connect(servers: dict[str, Any], workdir: Path) -> Iterator[Registry]:
    try:
        from anyio.from_thread import start_blocking_portal
        from mcp import Client  # noqa: F401 -- check the optional extra before starting any servers
    except ImportError:
        raise MCPError("MCP support needs the optional dependencies; install freeloop[mcp]") from None

    def close(name: str, cm: AbstractContextManager) -> None:
        try:
            # Never throw the main thread's KeyboardInterrupt into an SDK task group.
            cm.__exit__(None, None, None)
        except Exception as exc:
            logger.warning("MCP server %s: shutdown failed: %s", name, _diagnostic(exc))

    with start_blocking_portal() as portal, ExitStack() as stack:
        registry = Registry(portal)
        for name, spec in servers.items():
            try:
                cm = portal.wrap_async_context_manager(_server(name, spec, workdir))
                tools = cm.__enter__()
                stack.callback(close, name, cm)
            except Exception as exc:
                raise MCPError(f"MCP server {name}: discovery failed: {_diagnostic(exc)}") from None
            for tool in tools:
                alias = tool.definition["function"]["name"]
                if alias in registry:
                    raise MCPError(f"MCP server {name}: duplicate tool name {alias}")
                registry[alias] = tool
        yield registry
