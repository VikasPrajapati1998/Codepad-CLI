"""A tiny MCP server for the tests: python mcp_server.py legacy|modern|both"""
import json
import os
import sys

era = sys.argv[1]
sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")
caps = {"tools": {}, "prompts": {}, "resources": {}}
nothing = {"type": "object", "properties": {}}
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m or "method" not in m:
        continue
    method, p = m["method"], m.get("params") or {}
    modern = "io.modelcontextprotocol/protocolVersion" in (p.get("_meta") or {})
    result = error = None
    if method == "initialize" and era != "modern":
        result = {"protocolVersion": "2025-06-18", "capabilities": caps, "serverInfo": {"name": "t"}}
    elif method == "server/discover" and era != "legacy":
        result = {"supportedVersions": ["2026-07-28"], "capabilities": caps}
    elif era == "modern" and not modern:
        error = {"code": -32602, "message": "needs _meta; supports 2026-07-28"}
    elif method == "tools/list" and not p.get("cursor"):
        result = {"nextCursor": "2", "tools": [{"name": "echo", "inputSchema": {
            "type": "object", "properties": {"text": {"type": "string"}}}}]}
    elif method == "tools/list":
        result = {"tools": [{"name": "fail", "inputSchema": nothing}, {"name": "die", "inputSchema": nothing}]}
    elif method == "prompts/list":
        result = {"prompts": [{"name": "greet", "arguments": [{"name": "who", "required": True}]}]}
    elif method == "prompts/get":
        text = f"Say hello to {p['arguments']['who']}"
        result = {"messages": [{"role": "user", "content": {"type": "text", "text": text}}]}
    elif method == "resources/list":
        result = {"resources": [{"uri": "mem://one", "name": "one"}]}
    elif method == "resources/read":
        result = {"contents": [{"uri": p["uri"], "text": "RES " + p["uri"]}]}
    elif method == "tools/call" and p["name"] == "echo":
        print("this is not JSON")
        result = {"content": [{"type": "text", "text": f"{p['arguments']['text']} {os.environ.get('X')}"}]}
    elif method == "tools/call" and p["name"] == "fail":
        result = {"content": [{"type": "text", "text": "it failed"}], "isError": True}
    elif method == "tools/call":
        sys.exit("dying")
    else:
        error = {"code": -32601, "message": "unknown method"}
    print(json.dumps({"jsonrpc": "2.0", "id": m["id"], **({"error": error} if error else {"result": result})}), flush=True)
