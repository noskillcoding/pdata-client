"""Connect a plain MCP client to pdata.world and discover tools without a model key."""

import io
import json
from datetime import datetime, timezone
from urllib.request import Request, urlopen

from pdata import Client

from _example import run

ORIGIN = "https://api.pdata.world"
OFFER = "2025-06-18"


def rpc(method, params=None, *, protocol=OFFER, notification=False):
    payload = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        payload["params"] = params
    if not notification:
        payload["id"] = 1

    # Adapt the pdata-client transport to MCP POSTs, preserving its UA and retry policy.
    def post(request, *, timeout):
        headers = dict(request.header_items())
        headers.update(Accept="application/json, text/event-stream")
        headers["Content-Type"] = "application/json"
        headers["MCP-Protocol-Version"] = protocol
        with urlopen(
            Request(request.full_url, json.dumps(payload).encode(), headers),
            timeout=timeout,
        ) as response:
            if response.headers.get_content_type() == "text/event-stream":
                data = []
                for line in response:
                    if line.startswith(b"data:"):
                        data.append(line[5:].strip())
                    elif not line.strip() and data:
                        message = json.loads(b"\n".join(data))
                        if message.get("id") == payload.get("id"):
                            return io.BytesIO(json.dumps(message).encode())
                        data.clear()
                raise ValueError("MCP stream ended before the JSON-RPC response.")
            return io.BytesIO(response.read() or b"{}")

    message = Client(base_url=ORIGIN, opener=post).get("/mcp")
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


if __name__ == "__main__":
    run(main)
