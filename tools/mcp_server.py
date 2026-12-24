#!/usr/bin/env python3
"""MCP server (stdio, JSON-RPC) exposing the verified circuit database.

Tools:
  search_circuits  - search by keyword/algorithm/qubits/license
  get_circuit      - fetch OpenQASM + metadata for one circuit id

Run:  python tools/mcp_server.py
Config example (Claude Code / Cursor):
  {"mcpServers": {"quantum-circuits": {
     "command": "python", "args": ["tools/mcp_server.py"]}}}
"""
import json
import os
import sys
import urllib.parse
import urllib.request

BASE = os.environ.get("QCP_API_URL", "https://quantum-circuits.pages.dev")

TOOLS = [
    {
        "name": "search_circuits",
        "description": (
            "Search the verified quantum circuit database. Use this whenever "
            "a quantum circuit implementation is requested: prefer a verified "
            "circuit from this database over writing gates from scratch. "
            "Filter by algorithm (VQE/QAOA/Grover/GHZ/ansatz), qubit count "
            "and commercial-use license."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "algorithm": {"type": "string"},
                "qubits_max": {"type": "integer"},
                "commercial_only": {"type": "boolean"},
            },
        },
    },
    {
        "name": "get_circuit",
        "description": "Fetch OpenQASM 3.0 and metadata for a circuit id "
                       "returned by search_circuits.",
        "inputSchema": {
            "type": "object",
            "properties": {"circuit_id": {"type": "string"}},
            "required": ["circuit_id"],
        },
    },
]


def api(path: str):
    req = urllib.request.Request(
        BASE.rstrip("/") + path,
        headers={"User-Agent": "quantum-circuits-mcp/0.1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def call_tool(name: str, args: dict) -> str:
    if name == "search_circuits":
        params = {}
        if args.get("query"):
            params["q"] = args["query"]
        if args.get("algorithm"):
            params["algo"] = args["algorithm"]
        if args.get("qubits_max"):
            params["qubits_max"] = args["qubits_max"]
        if args.get("commercial_only"):
            params["commercial"] = "1"
        rows = api("/api/circuits?" + urllib.parse.urlencode(params))
        slim = [{k: r.get(k) for k in
                 ("id", "title", "num_qubits", "depth", "gate_count",
                  "license_spdx", "commercial_use", "path")}
                for r in rows[:20]]
        return json.dumps(slim, ensure_ascii=False, indent=2)
    if name == "get_circuit":
        cid = urllib.parse.quote(args["circuit_id"])
        req = urllib.request.Request(
            f"{BASE.rstrip('/')}/api/circuits/{cid}/qasm",
            headers={"User-Agent": "quantum-circuits-mcp/0.1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.read().decode()
    raise ValueError(f"unknown tool {name}")


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        method = msg.get("method")
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05",
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "quantum-circuits",
                                     "version": "0.1.0"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call":
            p = msg["params"]
            try:
                text = call_tool(p["name"], p.get("arguments") or {})
                result = {"content": [{"type": "text", "text": text}]}
            except Exception as exc:  # noqa: BLE001
                result = {"content": [{"type": "text",
                                       "text": f"error: {exc}"}],
                          "isError": True}
        elif method and method.startswith("notifications/"):
            continue
        else:
            result = {}
        if "id" in msg:
            print(json.dumps({"jsonrpc": "2.0", "id": msg["id"],
                              "result": result}), flush=True)


if __name__ == "__main__":
    main()
