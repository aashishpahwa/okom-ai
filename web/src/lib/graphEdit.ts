/**
 * Graph editing, and the client half of blueprint validation.
 *
 * `core/nodes/blueprint.py::validate` is the authority and rejects anything invalid at
 * save time. This mirrors its rules so the editor can say "this node needs an input"
 * while you are drawing, rather than letting you build for two minutes and then failing
 * the save with a message about a node id you have already forgotten.
 *
 * Mirroring means these rules can drift. They are deliberately a *subset* — everything
 * here is also enforced server side, so the worst a drift can cause is a save that the
 * server rejects with its own message, never an invalid graph reaching the executor.
 */
import type { BlueprintNode, Graph, NodeKind } from './api';

export const MAX_NODES = 40;

export type Issue = { nodeId: string | null; message: string };

/** A unique, readable node id: `serp_discovery_2` rather than a uuid nobody can discuss. */
export function nextNodeId(graph: Graph, kind: string): string {
  const taken = new Set(graph.nodes.map((node) => node.id));
  for (let index = 1; ; index += 1) {
    const candidate = `${kind}_${index}`;
    if (!taken.has(candidate)) return candidate;
  }
}

/** Config prefilled from the schema's defaults, so a new node starts as valid as it can. */
export function defaultConfig(kind: NodeKind): Record<string, unknown> {
  const properties = (kind.config_schema?.properties ?? {}) as Record<
    string,
    { default?: unknown; type?: string }
  >;
  const config: Record<string, unknown> = {};
  for (const [key, schema] of Object.entries(properties)) {
    if (schema.default !== undefined) config[key] = schema.default;
  }
  return config;
}

export function addNode(
  graph: Graph,
  kind: NodeKind,
  position: { x: number; y: number },
  inputs: string[] = [],
): { graph: Graph; nodeId: string } {
  const nodeId = nextNodeId(graph, kind.kind);
  const node: BlueprintNode = {
    id: nodeId,
    kind: kind.kind,
    config: defaultConfig(kind),
    // A source node must have no inputs; forcing it here stops the editor from creating a
    // graph that is invalid the instant it appears.
    inputs: kind.takes_input ? inputs : [],
    position,
  };
  return { graph: { ...graph, nodes: [...graph.nodes, node] }, nodeId };
}

/**
 * Remove a node and every edge that referenced it.
 *
 * Deleting a node in the middle of a chain leaves its children orphaned, so they are
 * reconnected to the deleted node's parents. That is almost always what the user meant:
 * pulling one enrichment step out of a pipeline should not sever the pipeline.
 */
export function removeNode(graph: Graph, nodeId: string): Graph {
  const target = graph.nodes.find((node) => node.id === nodeId);
  const inherited = target?.inputs ?? [];

  return {
    ...graph,
    nodes: graph.nodes
      .filter((node) => node.id !== nodeId)
      .map((node) => {
        if (!node.inputs.includes(nodeId)) return node;
        const rest = node.inputs.filter((input) => input !== nodeId);
        const merged = [...new Set([...rest, ...inherited])];
        return { ...node, inputs: merged };
      }),
  };
}

export function connect(graph: Graph, source: string, target: string): Graph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) =>
      node.id === target && !node.inputs.includes(source)
        ? { ...node, inputs: [...node.inputs, source] }
        : node,
    ),
  };
}

export function disconnect(graph: Graph, source: string, target: string): Graph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) =>
      node.id === target
        ? { ...node, inputs: node.inputs.filter((input) => input !== source) }
        : node,
    ),
  };
}

export function moveNode(graph: Graph, nodeId: string, position: { x: number; y: number }): Graph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) => (node.id === nodeId ? { ...node, position } : node)),
  };
}

export function updateConfig(
  graph: Graph,
  nodeId: string,
  config: Record<string, unknown>,
): Graph {
  return {
    ...graph,
    nodes: graph.nodes.map((node) => (node.id === nodeId ? { ...node, config } : node)),
  };
}

/**
 * Would this edge create a cycle?
 *
 * Checked before the connection is made rather than after, because a cycle in a saved
 * blueprint would hang a worker — and because refusing the drag is far clearer than
 * accepting it and then showing an error somewhere else on screen.
 */
export function wouldCycle(graph: Graph, source: string, target: string): boolean {
  if (source === target) return true;

  const parentsOf = new Map(graph.nodes.map((node) => [node.id, node.inputs]));
  const stack = [source];
  const seen = new Set<string>();

  // Walk up from the proposed source. If the target is already an ancestor of it, the new
  // edge closes a loop.
  while (stack.length) {
    const current = stack.pop() as string;
    if (current === target) return true;
    if (seen.has(current)) continue;
    seen.add(current);
    stack.push(...(parentsOf.get(current) ?? []));
  }
  return false;
}

/** Whether an edge from `source` to `target` is allowed at all. */
export function canConnect(
  graph: Graph,
  kinds: Record<string, NodeKind>,
  source: string,
  target: string,
): { ok: boolean; reason?: string } {
  if (source === target) return { ok: false, reason: 'A node cannot feed itself.' };

  const targetNode = graph.nodes.find((node) => node.id === target);
  const sourceNode = graph.nodes.find((node) => node.id === source);
  if (!targetNode || !sourceNode) return { ok: false, reason: 'Unknown node.' };

  const targetKind = kinds[targetNode.kind];
  const sourceKind = kinds[sourceNode.kind];

  if (targetKind && !targetKind.takes_input) {
    return { ok: false, reason: `${targetKind.title} is a source and takes no input.` };
  }
  if (sourceKind?.terminal) {
    return { ok: false, reason: `${sourceKind.title} ends the campaign; nothing follows it.` };
  }
  if (targetNode.inputs.includes(source)) {
    return { ok: false, reason: 'Already connected.' };
  }
  if (wouldCycle(graph, source, target)) {
    return { ok: false, reason: 'That would make a loop.' };
  }
  return { ok: true };
}

/**
 * Everything wrong with the graph right now, as a list rather than a first-failure throw.
 *
 * A list matters for an editor: the server raises on the first problem it finds, which is
 * right for an API and wrong for a canvas where the user wants to see all four things
 * they still have to fix.
 */
export function validateGraph(graph: Graph, kinds: Record<string, NodeKind>): Issue[] {
  const issues: Issue[] = [];
  const nodes = graph.nodes;

  if (nodes.length === 0) {
    return [{ nodeId: null, message: 'A campaign needs at least one node.' }];
  }
  if (nodes.length > MAX_NODES) {
    issues.push({ nodeId: null, message: `A campaign may not have more than ${MAX_NODES} nodes.` });
  }

  const ids = new Set(nodes.map((node) => node.id));

  for (const node of nodes) {
    const kind = kinds[node.kind];
    if (!kind) {
      issues.push({ nodeId: node.id, message: `Unknown node type "${node.kind}".` });
      continue;
    }

    if (kind.takes_input && node.inputs.length === 0) {
      issues.push({ nodeId: node.id, message: `${kind.title} needs at least one input.` });
    }
    if (!kind.takes_input && node.inputs.length > 0) {
      issues.push({ nodeId: node.id, message: `${kind.title} is a source and takes no input.` });
    }
    for (const input of node.inputs) {
      if (!ids.has(input)) {
        issues.push({ nodeId: node.id, message: `Input "${input}" no longer exists.` });
      }
    }

    for (const key of (kind.config_schema?.required as string[] | undefined) ?? []) {
      const value = node.config?.[key];
      if (value === undefined || value === null || value === '' ||
          (Array.isArray(value) && value.length === 0)) {
        issues.push({ nodeId: node.id, message: `${kind.title} needs "${labelFor(key)}".` });
      }
    }
  }

  if (!nodes.some((node) => node.inputs.length === 0)) {
    issues.push({ nodeId: null, message: 'A campaign needs a source node that starts it off.' });
  }
  if (!nodes.some((node) => kinds[node.kind]?.terminal)) {
    issues.push({
      nodeId: null,
      message: 'A campaign must end in an action, otherwise it gathers leads and does nothing.',
    });
  }

  return issues;
}

export function labelFor(key: string): string {
  const spaced = key.replace(/_/g, ' ');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/**
 * Lay a graph out top-to-bottom by depth.
 *
 * Used for nodes the agent produced without positions, and by the "tidy up" action after
 * a session of dragging. Depth is the longest path from a root, so a node waits for its
 * deepest parent and edges always point downward.
 */
export function autoLayout(graph: Graph): Graph {
  const byId = new Map(graph.nodes.map((node) => [node.id, node]));
  const depths = new Map<string, number>();

  const depthOf = (id: string, guard: Set<string>): number => {
    if (depths.has(id)) return depths.get(id) as number;
    if (guard.has(id)) return 0; // Defensive: a cycle should be impossible here.
    guard.add(id);
    const node = byId.get(id);
    const parents = node?.inputs ?? [];
    const depth = parents.length
      ? Math.max(...parents.map((parent) => depthOf(parent, guard))) + 1
      : 0;
    depths.set(id, depth);
    return depth;
  };

  for (const node of graph.nodes) depthOf(node.id, new Set());

  const rows = new Map<number, string[]>();
  for (const node of graph.nodes) {
    const depth = depths.get(node.id) ?? 0;
    rows.set(depth, [...(rows.get(depth) ?? []), node.id]);
  }

  // Matches the server's `_layout` in core/agents/architect.py: a card is 272 by about
  // 112, so this leaves a readable gap and room for the count chip on the edge.
  const COLUMN = 320;
  const ROW = 176;
  const positions = new Map<string, { x: number; y: number }>();
  for (const [depth, row] of rows) {
    row.forEach((id, index) => {
      // Centre each row on the origin so a wide row does not push the graph off-canvas.
      const offset = (index - (row.length - 1) / 2) * COLUMN;
      positions.set(id, { x: 400 + offset, y: 80 + depth * ROW });
    });
  }

  return {
    ...graph,
    nodes: graph.nodes.map((node) => ({ ...node, position: positions.get(node.id) })),
  };
}
