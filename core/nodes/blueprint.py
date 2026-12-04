"""Blueprint validation and traversal.

The architect agent is a language model, so its proposals are untrusted input. Everything
that reaches the executor passes through `validate` first: a graph with a cycle would hang
a worker, an unknown kind would dead-letter every job, and a config missing its required
fields would fail deep inside a handler after the user had already been charged.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from core.errors import ValidationError
from core.nodes import registry

MAX_NODES = 40


def with_company_pipeline(graph: dict[str, Any], expected_leads: int = 50) -> dict[str, Any]:
    """Enforce resolution → gate on every new company-source path before research/actions."""
    from copy import deepcopy

    from core.nodes.company_discovery import plan

    graph = deepcopy(graph)
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return graph
    ids = {n.get("id") for n in nodes if isinstance(n, dict) and isinstance(n.get("id"), str)}
    for source in list(nodes):
        if not isinstance(source, dict) or source.get("kind") != "company_discovery":
            continue
        source_id = source.get("id")
        if not isinstance(source_id, str) or not source_id:
            continue
        config = dict(source.get("config") or {})
        config.setdefault("target_count", expected_leads)
        config["source_node_id"] = source_id
        config = plan(config)
        source["config"] = config
        parent = source
        for kind in ("resolve_company_domains", "operating_company_gate"):
            children = [
                n for n in nodes if isinstance(n, dict) and parent["id"] in (n.get("inputs") or [])
            ]
            child = next((n for n in children if n.get("kind") == kind), None)
            if child is None:
                name = f"{source['id']}_{kind}"
                while name in ids:
                    name += "_1"
                ids.add(name)
                child = {"id": name, "kind": kind, "config": dict(config), "inputs": [parent["id"]]}
                nodes.append(child)
            else:
                if child.get("inputs") != [parent["id"]]:
                    raise ValidationError(
                        "Company resolution/gates need a single source plan; merge after the gate."
                    )
                child["config"] = dict(config)
            for other in children:
                if other is not child:
                    if not isinstance(other.get("inputs"), list):
                        continue
                    other["inputs"] = list(
                        dict.fromkeys(
                            child["id"] if p == parent["id"] else p for p in other["inputs"]
                        )
                    )
            parent = child
    return graph


def with_organisation_extraction(graph: dict[str, Any]) -> dict[str, Any]:
    """Normalise new architect proposals only; never rewrite saved campaigns.

    Every page-search edge crosses an extraction node before downstream enrichment.
    Existing extraction children are reused, making repeated proposals idempotent.
    """
    from copy import deepcopy

    graph = deepcopy(graph)
    nodes = graph.get("nodes") or []
    ids = {n.get("id") for n in nodes if isinstance(n, dict)}
    for source in list(nodes):
        if not isinstance(source, dict) or source.get("kind") != "serp_discovery":
            continue
        children = [
            n for n in nodes if isinstance(n, dict) and source.get("id") in (n.get("inputs") or [])
        ]
        if not children:
            continue
        extractor = next((n for n in children if n.get("kind") == "extract_organisations"), None)
        if extractor is None:
            node_id = f"{source['id']}_organisations"
            while node_id in ids:
                node_id += "_1"
            ids.add(node_id)
            extractor = {
                "id": node_id,
                "kind": "extract_organisations",
                "config": {},
                "inputs": [source["id"]],
            }
            nodes.append(extractor)
        for child in children:
            if child.get("kind") != "extract_organisations":
                child["inputs"] = [
                    extractor["id"] if p == source["id"] else p for p in child["inputs"]
                ]
    graph["nodes"] = nodes
    return graph


@dataclass(slots=True)
class Blueprint:
    nodes: list[dict[str, Any]] = field(default_factory=list)
    notes: str = ""

    @classmethod
    def from_graph(cls, graph: dict[str, Any]) -> Blueprint:
        return cls(nodes=list(graph.get("nodes") or []), notes=str(graph.get("notes") or ""))

    def to_graph(self) -> dict[str, Any]:
        return {"nodes": self.nodes, "notes": self.notes}

    def by_id(self) -> dict[str, dict[str, Any]]:
        return {node["id"]: node for node in self.nodes}

    def roots(self) -> list[dict[str, Any]]:
        return [n for n in self.nodes if not n.get("inputs")]

    def children_of(self, node_id: str) -> list[dict[str, Any]]:
        return [n for n in self.nodes if node_id in (n.get("inputs") or [])]

    def topological_order(self) -> list[dict[str, Any]]:
        """Nodes in dependency order. Assumes `validate` has already ruled out cycles."""
        indegree = {n["id"]: len(n.get("inputs") or []) for n in self.nodes}
        lookup = self.by_id()
        queue = [nid for nid, degree in indegree.items() if degree == 0]
        ordered: list[dict[str, Any]] = []

        while queue:
            nid = queue.pop(0)
            ordered.append(lookup[nid])
            for child in self.children_of(nid):
                indegree[child["id"]] -= 1
                if indegree[child["id"]] == 0:
                    queue.append(child["id"])

        return ordered

    def declared_fields(self) -> list[dict[str, str]]:
        """Every lead column this blueprint will produce, in the order nodes create them.

        This is what seeds `lead_schemas`, which is how the UI renders a table for a
        campaign shape nobody wrote a component for.
        """
        seen: set[str] = set()
        fields: list[dict[str, str]] = []

        for node in self.topological_order():
            kind = registry.get(node.get("kind", ""))
            if kind is None:
                continue

            keys: list[tuple[str, str]] = [(key, kind.title) for key in kind.emits]
            # research_entity invents its own columns; they are the point of the node.
            if kind.kind == "research_entity":
                for spec in node.get("config", {}).get("fields", []) or []:
                    if isinstance(spec, dict) and spec.get("key"):
                        keys.append((str(spec["key"]), str(spec.get("description", ""))))

            for key, description in keys:
                if key in seen:
                    continue
                seen.add(key)
                fields.append(
                    {
                        "key": key,
                        "label": key.replace("_", " ").capitalize(),
                        "description": description,
                        "source_node": node.get("id", ""),
                    }
                )

        return fields


def validate(graph: dict[str, Any]) -> Blueprint:
    """Check a blueprint is executable. Raises ValidationError with a fixable message.

    The messages are written to be handed straight back to the architect agent so it can
    correct its own proposal, which is why they name the node and say what is wrong rather
    than just failing.
    """
    if not isinstance(graph, dict):
        raise ValidationError("A blueprint must be an object with a 'nodes' array.")

    nodes = graph.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValidationError("A blueprint needs at least one node.")
    if len(nodes) > MAX_NODES:
        raise ValidationError(f"A blueprint may not have more than {MAX_NODES} nodes.")

    seen_ids: set[str] = set()
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            raise ValidationError(f"Node at position {index} is not an object.")

        node_id = node.get("id")
        if not node_id or not isinstance(node_id, str):
            raise ValidationError(f"Node at position {index} needs a string id.")
        if node_id in seen_ids:
            raise ValidationError(f"Duplicate node id {node_id!r}.")
        seen_ids.add(node_id)

        kind = registry.get(node.get("kind", ""))
        if kind is None:
            known = ", ".join(sorted(registry.REGISTRY))
            raise ValidationError(
                f"Node {node_id!r} uses unknown kind {node.get('kind')!r}. Available: {known}"
            )

        inputs = node.get("inputs") or []
        if not isinstance(inputs, list):
            raise ValidationError(f"Node {node_id!r} has a non-list 'inputs'.")

        if not kind.takes_input and inputs:
            raise ValidationError(
                f"Node {node_id!r} is a {kind.kind} source and must not have inputs."
            )
        if kind.takes_input and not inputs:
            raise ValidationError(f"Node {node_id!r} ({kind.kind}) needs at least one input node.")

        _validate_config(node_id, kind, node.get("config") or {})
        if kind.kind in {"company_discovery", "operating_company_gate"}:
            from core.nodes.company_discovery import plan

            plan(node.get("config") or {})

    # Inputs must point at real nodes.
    for node in nodes:
        for parent in node.get("inputs") or []:
            if parent not in seen_ids:
                raise ValidationError(
                    f"Node {node['id']!r} lists input {parent!r}, which is not in the blueprint."
                )

    _reject_cycles(nodes)
    _validate_company_pipelines(nodes)

    blueprint = Blueprint.from_graph(graph)
    if not blueprint.roots():
        raise ValidationError("A blueprint needs at least one source node with no inputs.")

    # A graph that gathers leads and does nothing with them is almost always a mistake by
    # the agent, and it silently burns credits.
    if not any(
        registry.get(n.get("kind", "")) and registry.REGISTRY[n["kind"]].terminal for n in nodes
    ):
        raise ValidationError(
            "A blueprint must end in an action, such as enroll_sequence. Otherwise it "
            "gathers leads and does nothing with them."
        )

    return blueprint


def _validate_config(node_id: str, kind: registry.NodeKind, config: dict[str, Any]) -> None:
    schema = kind.config_schema
    properties: dict[str, Any] = schema.get("properties", {})

    for required in schema.get("required", []):
        if config.get(required) in (None, "", [], {}):
            raise ValidationError(
                f"Node {node_id!r} ({kind.kind}) is missing required config {required!r}."
            )

    unknown = set(config) - set(properties)
    if unknown:
        allowed = ", ".join(sorted(properties)) or "(none)"
        raise ValidationError(
            f"Node {node_id!r} ({kind.kind}) has unknown config keys: "
            f"{', '.join(sorted(unknown))}. Allowed: {allowed}"
        )

    for key, value in config.items():
        expected = properties[key].get("type")
        if expected and not _type_matches(expected, value):
            raise ValidationError(
                f"Node {node_id!r} config {key!r} should be a {expected}, got "
                f"{type(value).__name__}."
            )


def _type_matches(expected: str, value: Any) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _reject_cycles(nodes: list[dict[str, Any]]) -> None:
    """A cycle would make the executor enqueue work forever."""
    children: dict[str, list[str]] = defaultdict(list)
    for node in nodes:
        for parent in node.get("inputs") or []:
            children[parent].append(node["id"])

    WHITE, GREY, BLACK = 0, 1, 2
    colour = {node["id"]: WHITE for node in nodes}

    def visit(node_id: str, trail: list[str]) -> None:
        colour[node_id] = GREY
        for child in children.get(node_id, []):
            if colour[child] == GREY:
                loop = " -> ".join([*trail, node_id, child])
                raise ValidationError(f"The blueprint contains a loop: {loop}")
            if colour[child] == WHITE:
                visit(child, [*trail, node_id])
        colour[node_id] = BLACK

    for node in nodes:
        if colour[node["id"]] == WHITE:
            visit(node["id"], [])


def _validate_company_pipelines(nodes: list[dict[str, Any]]) -> None:
    """Make company resolution and gating a graph invariant for every save path."""
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for node in nodes:
        for parent in node.get("inputs") or []:
            children[parent].append(node)

    for source in (node for node in nodes if node["kind"] == "company_discovery"):
        source_children = children[source["id"]]
        if len(source_children) != 1 or source_children[0]["kind"] != "resolve_company_domains":
            raise ValidationError(
                f"Company discovery node {source['id']!r} must be followed directly by exactly "
                "one resolve_company_domains node before any research or action."
            )
        resolver = source_children[0]
        if resolver.get("inputs") != [source["id"]]:
            raise ValidationError(
                "Company resolution nodes need one company_discovery input; merge only after "
                "the operating_company_gate."
            )

        resolver_children = children[resolver["id"]]
        if len(resolver_children) != 1 or resolver_children[0]["kind"] != "operating_company_gate":
            raise ValidationError(
                f"Company resolver node {resolver['id']!r} must be followed directly by exactly "
                "one operating_company_gate before any research or action."
            )
        gate = resolver_children[0]
        if gate.get("inputs") != [resolver["id"]]:
            raise ValidationError(
                "Operating-company gates need one resolve_company_domains input; merge only "
                "after the gate."
            )
        if gate.get("config", {}).get("source_node_id") != source["id"]:
            raise ValidationError(
                f"Operating-company gate {gate['id']!r} must name source_node_id "
                f"{source['id']!r} for durable refill continuation."
            )
