"""Discover MCP tools and call search_suggest without a model key."""

import json
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from pdata import USER_AGENT

from _example import run

ORIGIN = "https://api.pdata.world"
OFFER = "2025-06-18"


def rpc(method, params=None, *, protocol=OFFER, notification=False):
    payload = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    if not notification:
        payload["id"] = 1

    request = Request(
        f"{ORIGIN}/mcp",
        json.dumps(payload).encode(),
        {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": protocol,
            "User-Agent": USER_AGENT,
        },
    )
    with urlopen(request, timeout=30) as response:
        if response.headers.get_content_type() == "text/event-stream":
            data = []
            for line in response:
                if line.startswith(b"data:"):
                    data.append(line[5:].strip())
                elif not line.strip() and data:
                    message = json.loads(b"\n".join(data))
                    if message.get("id") == payload.get("id"):
                        break
                    data.clear()
            else:
                raise ValueError("MCP stream ended before the JSON-RPC response.")
        else:
            message = json.loads(response.read() or b"{}")
    if "error" in message:
        raise ValueError(message["error"]["message"])
    return message.get("result")


def main():
    ready = rpc(
        "initialize",
        {
            "protocolVersion": OFFER,
            "capabilities": {},
            "clientInfo": {"name": "pdata-world-example", "version": "1.0"},
        },
    )
    protocol = ready["protocolVersion"]
    rpc("notifications/initialized", protocol=protocol, notification=True)
    tools = rpc("tools/list", protocol=protocol)["tools"]
    now = datetime.now(timezone.utc).isoformat()
    print(f"{len(tools)} tools | read at {now} (UTC) | {ORIGIN}/mcp")
    for tool in tools:
        print(tool["name"])
    result = rpc(
        "tools/call",
        {"name": "search_suggest", "arguments": {"q": "fed", "limit": 1}},
        protocol=protocol,
    )
    print(json.dumps(result, indent=2))
    if result.get("isError"):
        raise ValueError("search_suggest returned an MCP tool error.")


if __name__ == "__main__":
    run(main)
