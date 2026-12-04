"""The MCP server: Okom's operations as tools for Claude, Codex and any other agent.

Layout:

- `registry.py`   the `MCPServer` instance, built once with the token verifier
- `auth.py`       who is calling (a PAT or an OAuth grant) and what they may do
- `tooling.py`    the decorator every tool goes through: scope check, audit row, errors
- `tools/`        the tools themselves, grouped the way the app's screens are
- `oauth.py`      Okom as an OAuth 2.1 authorization server for its own MCP resource
- `server.py`     mounts all of it into the FastAPI app

Tools call `api/services/*` and the repositories directly. They never call the REST API
over HTTP, and they never re-implement a router.
"""
