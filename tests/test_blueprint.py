"""Blueprint validation.

Blueprints come from a language model, so they are untrusted input. Every one of these
cases is something a model plausibly emits and that would otherwise fail deep in the
executor, after the user had already been charged.
"""

from __future__ import annotations

import pytest

from core.errors import ValidationError
from core.nodes import blueprint as bp
from core.nodes import registry


def node(node_id: str, kind: str, config: dict | None = None, inputs: list[str] | None = None):
    return {"id": node_id, "kind": kind, "config": config or {}, "inputs": inputs or []}


SEED = node("seed", "seed_input", {"values": ["https://example.com/post"]})
SEQ = node(
    "seq", "enroll_sequence", {"steps": [{"label": "A", "delay_days": 0, "prompt": "hi"}]}, ["seed"]
)


def test_minimal_blueprint_is_valid() -> None:
    result = bp.validate({"nodes": [SEED, SEQ]})
    assert [n["id"] for n in result.topological_order()] == ["seed", "seq"]


def test_empty_blueprint_is_rejected() -> None:
    with pytest.raises(ValidationError, match="at least one node"):
        bp.validate({"nodes": []})


def test_unknown_kind_lists_the_alternatives() -> None:
    """The message goes back to the agent, so it must say what it could have used."""
    with pytest.raises(ValidationError) as exc:
        bp.validate({"nodes": [SEED, node("x", "send_carrier_pigeon", inputs=["seed"]), SEQ]})

    assert "send_carrier_pigeon" in str(exc.value)
    assert "serp_discovery" in str(exc.value)


def test_cycle_is_rejected_with_the_path() -> None:
    """A loop would make the executor enqueue work forever."""
    a = node("a", "dedupe", {}, ["b"])
    b = node("b", "dedupe", {}, ["a"])
    with pytest.raises(ValidationError, match="loop"):
        bp.validate({"nodes": [SEED, a, b, SEQ]})


def test_input_pointing_at_a_missing_node_is_rejected() -> None:
    with pytest.raises(ValidationError, match="not in the blueprint"):
        bp.validate({"nodes": [SEED, node("f", "dedupe", {}, ["ghost"]), SEQ]})


def test_duplicate_ids_are_rejected() -> None:
    with pytest.raises(ValidationError, match="Duplicate node id"):
        bp.validate({"nodes": [SEED, SEED, SEQ]})


def test_source_node_may_not_take_input() -> None:
    bad = node("s2", "seed_input", {"values": ["x"]}, ["seed"])
    with pytest.raises(ValidationError, match="must not have inputs"):
        bp.validate({"nodes": [SEED, bad, SEQ]})


def test_non_source_node_needs_input() -> None:
    orphan = node("d", "dedupe", {}, [])
    with pytest.raises(ValidationError, match="needs at least one input"):
        bp.validate({"nodes": [SEED, orphan, SEQ]})


def test_missing_required_config_is_rejected() -> None:
    with pytest.raises(ValidationError, match="required config"):
        bp.validate({"nodes": [node("seed", "seed_input", {})], "notes": ""})


def test_unknown_config_key_is_rejected() -> None:
    """Catches an agent inventing a config field the handler would silently ignore."""
    bad = node("seed", "seed_input", {"values": ["x"], "colour": "blue"})
    with pytest.raises(ValidationError, match="unknown config keys"):
        bp.validate({"nodes": [bad, SEQ]})


def test_wrong_config_type_is_rejected() -> None:
    bad = node("seed", "seed_input", {"values": "not-a-list"})
    with pytest.raises(ValidationError, match="should be a array"):
        bp.validate({"nodes": [bad, SEQ]})


def test_blueprint_without_an_action_is_rejected() -> None:
    """Gathering leads and doing nothing burns credits for no outcome."""
    with pytest.raises(ValidationError, match="must end in an action"):
        bp.validate({"nodes": [SEED, node("d", "dedupe", {}, ["seed"])]})


def test_node_limit_is_enforced() -> None:
    nodes = [SEED] + [node(f"n{i}", "dedupe", {}, ["seed"]) for i in range(45)] + [SEQ]
    with pytest.raises(ValidationError, match="more than"):
        bp.validate({"nodes": nodes})


# ─── Derived data ────────────────────────────────────────────────────────────


def test_declared_fields_include_agent_invented_columns() -> None:
    """research_entity's fields become lead columns; that is the point of the node."""
    research = node(
        "res",
        "research_entity",
        {
            "fields": [
                {"key": "recent_post", "description": "their latest article"},
                {"key": "outreach_angle", "description": "why they would care"},
            ]
        },
        ["seed"],
    )
    graph = {
        "nodes": [
            SEED,
            research,
            node(
                "seq",
                "enroll_sequence",
                {"steps": [{"label": "A", "delay_days": 0, "prompt": "hi"}]},
                ["res"],
            ),
        ]
    }

    keys = [f["key"] for f in bp.validate(graph).declared_fields()]
    assert "recent_post" in keys
    assert "outreach_angle" in keys
    assert "seed" in keys  # from the source node


def test_declared_fields_are_unique_and_ordered_by_dependency() -> None:
    discovery = node("find", "serp_discovery", {"queries": ["a"]})
    contact = node("c", "find_contact", {}, ["find"])
    seq = node(
        "seq", "enroll_sequence", {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]}, ["c"]
    )

    fields = bp.validate({"nodes": [discovery, contact, seq]}).declared_fields()
    keys = [f["key"] for f in fields]

    assert len(keys) == len(set(keys)), "a column must not be declared twice"
    assert keys.index("domain") < keys.index("email"), "discovery runs before contact finding"


def test_topological_order_handles_a_join() -> None:
    """Two branches feeding one node must both come before it."""
    a = node("a", "serp_discovery", {"queries": ["one"]})
    b = node("b", "serp_discovery", {"queries": ["two"]})
    merge = node("m", "dedupe", {}, ["a", "b"])
    seq = node(
        "seq", "enroll_sequence", {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]}, ["m"]
    )

    order = [n["id"] for n in bp.validate({"nodes": [a, b, merge, seq]}).topological_order()]
    assert order.index("a") < order.index("m")
    assert order.index("b") < order.index("m")
    assert order.index("m") < order.index("seq")


# ─── Cost ────────────────────────────────────────────────────────────────────


def test_estimate_scales_with_lead_count() -> None:
    graph = {"nodes": [SEED, node("c", "find_contact", {}, ["seed"]), SEQ]}
    small = registry.estimate_cost(graph, 10).total_credits
    large = registry.estimate_cost(graph, 100).total_credits
    assert large > small * 5


def test_sequence_cost_counts_every_step() -> None:
    """Three steps means three emails per lead, not one."""
    one = {
        "nodes": [
            SEED,
            node(
                "s",
                "enroll_sequence",
                {"steps": [{"label": "A", "delay_days": 0, "prompt": "x"}]},
                ["seed"],
            ),
        ]
    }
    three = {
        "nodes": [
            SEED,
            node(
                "s",
                "enroll_sequence",
                {"steps": [{"label": f"S{i}", "delay_days": i, "prompt": "x"} for i in range(3)]},
                ["seed"],
            ),
        ]
    }

    assert (
        registry.estimate_cost(three, 50).total_credits
        > registry.estimate_cost(one, 50).total_credits * 2
    )


def test_every_registered_kind_has_a_handler() -> None:
    """A kind the agent can propose but the worker cannot run would dead-letter at runtime."""
    from core.nodes.handlers import HANDLERS

    assert set(registry.REGISTRY) - set(HANDLERS) == set()


def test_registry_descriptions_are_agent_ready() -> None:
    """The agent picks nodes from these strings, so they cannot be empty."""
    for kind in registry.describe_all():
        assert kind["description"].strip(), f"{kind['kind']} has no description"
        assert kind["config_schema"]["type"] == "object"
