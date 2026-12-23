"""A tiny MCP server over stdio for tests: tools echo, add, fail and crash."""
import json
import sys

TOOLS = [
    {"name": "echo", "description": "Say it back", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "add", "description": "Add two numbers", "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}},
    {"name": "fail", "description": "Always an error", "inputSchema": {"type": "object"}},
    {"name": "crash", "description": "Stops the server", "inputSchema": {"type": "object"}},
]

print("banner text that is not JSON", flush=True)
for line in sys.stdin:
    msg = json.loads(line)
    if "id" not in msg:
        continue
    method, rid = msg["method"], msg["id"]
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1"}}
    elif method == "tools/list":
        cursor = (msg.get("params") or {}).get("cursor")
        result = {"tools": TOOLS[2:]} if cursor else {"tools": TOOLS[:2], "nextCursor": "p2"}
    elif method == "tools/call":
        name, args = msg["params"]["name"], msg["params"].get("arguments") or {}
        if name == "echo":
            result = {"content": [{"type": "text", "text": "echo: " + str(args.get("text", ""))}]}
        elif name == "add":
            result = {"content": [], "structuredContent": {"sum": args["a"] + args["b"]}}
        elif name == "fail":
            result = {"content": [{"type": "text", "text": "nope"}], "isError": True}
        else:
            print("going down", file=sys.stderr, flush=True)
            sys.exit(1)
    else:
        print(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "no"}}), flush=True)
        continue
    print(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}), flush=True)
