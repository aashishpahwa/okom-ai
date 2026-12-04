"""Use cases shared by the REST routers and the MCP tools.

A router and a tool are two doors onto one operation. Anything that is more than a single
repository call lives here, so "run a campaign" from Claude and "run a campaign" from the
Run button are the same function with the same guards. A tool that re-implements a router
is a review reject.
"""
