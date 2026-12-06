"""Tiny handshake-era MCP peer (also used by the HTTP fixture); independent of the client SDK."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

SCHEMA = {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}


def reply(msg, mode="normal"):
    method = msg["method"]
    if "id" not in msg:
        return None
    res = {"jsonrpc": "2.0", "id": msg["id"]}
    if method == "initialize":
        data = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1"}}
    elif method == "tools/list":
        page2 = msg.get("params", {}).get("cursor") == "page2"
        name = "other.tool" if page2 and mode != "duplicate" else "lookup"
        data = {"tools": [{"name": name, "inputSchema": SCHEMA, "description": "Look up a value"}]}
        if not page2 or mode == "cycle":
            data["nextCursor"] = "page2"
    elif method == "tools/call":
        query = msg["params"]["arguments"]["query"]
        if query == "slow":
            time.sleep(120)
        if query == "rpc-error":
            return {**res, "error": {"code": -32602, "message": "bad query"}}
        data = {"isError": query == "error", "content": [{"type": "text", "text": query}],
                "structuredContent": {"name": msg["params"]["name"], "label": os.getenv("LABEL"),
                                      "hasKey": "OPENROUTER_API_KEY" in os.environ}}
        if query == "binary":
            data["content"].append({"type": "image", "data": "QUJD", "mimeType": "image/png"})
    else:
        return {**res, "error": {"code": -32601, "message": "method not found"}}
    return {**res, "result": data}


if __name__ == "__main__":
    tag = os.getenv("TAG", "fixture")
    Path(f"{tag}.pid").write_text(str(os.getpid()))
    mode = os.getenv("MODE", "normal")
    for line in sys.stdin:
        msg = json.loads(line)
        with open(f"{tag}.requests", "a") as log:
            log.write(line)
        if mode == "stall":
            time.sleep(120)
        response = reply(msg, mode)
        if response:
            print(json.dumps(response), flush=True)
