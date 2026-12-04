/**
 * Graph editing rules.
 *
 * These mirror `core/nodes/blueprint.py::validate`, and the mirroring is the reason they
 * are worth testing: the server is the authority, so a drift here shows up as a save the
 * user is allowed to attempt and the API then rejects. Cheap to catch, annoying to hit.
 *
 * The cases that matter are the graph-shaped ones — a diamond where two branches rejoin
 * looks like a cycle to a naive check, and deleting a node from the middle of a chain has
 * to reconnect around it rather than orphan everything downstream.
 */
import { describe, expect, it } from 'vitest';
import type { Graph, NodeKind } from '@/lib/api';
import {
  addNode,
  autoLayout,
  canConnect,
  connect,
  defaultConfig,
  disconnect,
  moveNode,
  nextNodeId,
  removeNode,
  updateConfig,
  validateGraph,
  wouldCycle,
} from '@/lib/graphEdit';

function makeKind(
  kind: string,
  category: string,
  takesInput: boolean,
  terminal: boolean,
  required: string[] = [],
): NodeKind {
  return {
    kind,
    category,
    title: kind,
    description: '',
    config_schema: {
      type: 'object',
      properties: { q: { type: 'string' }, size: { type: 'integer', default: 10 } },
      required,
    },
    emits: [],
    cost_per_lead: 0,
    cost_flat: 0,
    takes_input: takesInput,
    terminal,
    blocking: false,
  } as NodeKind;
}

const KINDS: Record<string, NodeKind> = {
  serp: makeKind('serp', 'source', false, false, ['q']),
  research: makeKind('research', 'enrich', true, false),
  filter: makeKind('filter', 'decide', true, false),
  enroll: makeKind('enroll', 'act', true, true),
};

/** serp → research → filter → enroll. The shape of most real campaigns. */
const chain: Graph = {
  nodes: [
    { id: 'a', kind: 'serp', config: { q: 'x' }, inputs: [] },
    { id: 'b', kind: 'research', config: {}, inputs: ['a'] },
    { id: 'c', kind: 'filter', config: {}, inputs: ['b'] },
    { id: 'd', kind: 'enroll', config: {}, inputs: ['c'] },
  ],
};

/** One source fanning out to two branches that rejoin at the terminal node. */
const diamond: Graph = {
  nodes: [
    { id: 'r', kind: 'serp', config: { q: 'x' }, inputs: [] },
    { id: 'l', kind: 'research', config: {}, inputs: ['r'] },
    { id: 'm', kind: 'research', config: {}, inputs: ['r'] },
    { id: 'j', kind: 'enroll', config: {}, inputs: ['l', 'm'] },
  ],
};

const inputsOf = (graph: Graph, id: string) => graph.nodes.find((n) => n.id === id)?.inputs ?? [];

describe('wouldCycle', () => {
  it('rejects a node feeding itself', () => {
    expect(wouldCycle(chain, 'a', 'a')).toBe(true);
  });

  it('rejects an edge back to an ancestor', () => {
    expect(wouldCycle(chain, 'd', 'a')).toBe(true);
    expect(wouldCycle(chain, 'c', 'b')).toBe(true);
  });

  it('allows an edge that skips forward down the chain', () => {
    expect(wouldCycle(chain, 'a', 'd')).toBe(false);
  });

  it('allows two branches to rejoin', () => {
    // The join already has both branches as parents; adding another forward edge into it
    // is still acyclic. A check that walked children instead of parents gets this wrong.
    expect(wouldCycle(diamond, 'l', 'j')).toBe(false);
    expect(wouldCycle(diamond, 'l', 'm')).toBe(false);
  });

  it('still catches a loop back to the shared root', () => {
    expect(wouldCycle(diamond, 'm', 'r')).toBe(true);
  });
});

describe('canConnect', () => {
  it('refuses to feed a source node', () => {
    expect(canConnect(chain, KINDS, 'b', 'a').ok).toBe(false);
  });

  it('refuses to continue past a terminal node', () => {
    expect(canConnect(chain, KINDS, 'd', 'b').ok).toBe(false);
  });

  it('refuses a duplicate edge', () => {
    expect(canConnect(chain, KINDS, 'a', 'b').ok).toBe(false);
  });

  it('allows a legitimate skip edge', () => {
    expect(canConnect(chain, KINDS, 'a', 'd').ok).toBe(true);
  });

  it('explains why, so the editor can say it out loud', () => {
    expect(canConnect(chain, KINDS, 'd', 'b').reason).toMatch(/ends the campaign/);
    expect(canConnect(chain, KINDS, 'c', 'b').reason).toMatch(/loop/);
  });
});

describe('removeNode', () => {
  it('reconnects children to the deleted node’s parents', () => {
    // Pulling one enrichment step out of a pipeline must not sever the pipeline.
    const without = removeNode(chain, 'b');
    expect(without.nodes.some((n) => n.id === 'b')).toBe(false);
    expect(inputsOf(without, 'c')).toEqual(['a']);
    expect(validateGraph(without, KINDS)).toEqual([]);
  });

  it('does not duplicate an input the child already had', () => {
    // c already takes a directly, and also via b. Removing b must leave one edge, not two.
    const withSkip = connect(chain, 'a', 'c');
    const without = removeNode(withSkip, 'b');
    expect(inputsOf(without, 'c')).toEqual(['a']);
  });

  it('leaves a child rootless when the deleted node had no parents', () => {
    const rootless = removeNode(chain, 'a');
    expect(inputsOf(rootless, 'b')).toEqual([]);
    expect(validateGraph(rootless, KINDS).map((i) => i.message)).toContainEqual(
      expect.stringMatching(/needs at least one input/),
    );
  });

  it('removes every edge that pointed at it, on both branches of a diamond', () => {
    const without = removeNode(diamond, 'l');
    expect(inputsOf(without, 'j')).toEqual(['m', 'r']);
  });
});

describe('connect and disconnect', () => {
  it('adds and removes an edge', () => {
    const linked = connect(chain, 'a', 'd');
    expect(inputsOf(linked, 'd')).toEqual(['c', 'a']);
    expect(inputsOf(disconnect(linked, 'a', 'd'), 'd')).toEqual(['c']);
  });

  it('is a no-op for an edge that does not exist', () => {
    expect(disconnect(chain, 'a', 'd')).toEqual(chain);
  });

  it('never mutates the graph it was given', () => {
    const before = JSON.stringify(chain);
    connect(chain, 'a', 'd');
    removeNode(chain, 'b');
    moveNode(chain, 'a', { x: 9, y: 9 });
    updateConfig(chain, 'a', { q: 'changed' });
    expect(JSON.stringify(chain)).toBe(before);
  });
});

describe('validateGraph', () => {
  it('passes a well-formed chain and a well-formed diamond', () => {
    expect(validateGraph(chain, KINDS)).toEqual([]);
    expect(validateGraph(diamond, KINDS)).toEqual([]);
  });

  it('reports an empty graph', () => {
    expect(validateGraph({ nodes: [] }, KINDS)).toHaveLength(1);
  });

  it('reports a flow that never acts on its leads', () => {
    const noTerminal: Graph = { nodes: chain.nodes.filter((n) => n.id !== 'd') };
    expect(validateGraph(noTerminal, KINDS).map((i) => i.message)).toContainEqual(
      expect.stringMatching(/must end in an action/),
    );
  });

  it('reports a flow with no source to start it', () => {
    const noRoot: Graph = {
      nodes: chain.nodes.map((n) => (n.id === 'a' ? { ...n, inputs: ['d'] } : n)),
    };
    expect(validateGraph(noRoot, KINDS).map((i) => i.message)).toContainEqual(
      expect.stringMatching(/needs a source node/),
    );
  });

  it('reports missing required config, against the node it belongs to', () => {
    const missing: Graph = {
      nodes: chain.nodes.map((n) => (n.id === 'a' ? { ...n, config: {} } : n)),
    };
    const issue = validateGraph(missing, KINDS).find((i) => i.nodeId === 'a');
    expect(issue?.message).toMatch(/needs "Q"/);
  });

  it('treats an empty string and an empty list as missing', () => {
    const blank: Graph = {
      nodes: chain.nodes.map((n) => (n.id === 'a' ? { ...n, config: { q: '' } } : n)),
    };
    expect(validateGraph(blank, KINDS).some((i) => i.nodeId === 'a')).toBe(true);
  });

  it('reports a source that has been given an input', () => {
    const wrong: Graph = {
      nodes: chain.nodes.map((n) => (n.id === 'a' ? { ...n, inputs: ['b'] } : n)),
    };
    expect(validateGraph(wrong, KINDS).map((i) => i.message)).toContainEqual(
      expect.stringMatching(/takes no input/),
    );
  });

  it('reports an input pointing at a node that is gone', () => {
    const dangling: Graph = {
      nodes: chain.nodes.map((n) => (n.id === 'c' ? { ...n, inputs: ['ghost'] } : n)),
    };
    expect(validateGraph(dangling, KINDS).map((i) => i.message)).toContainEqual(
      expect.stringMatching(/no longer exists/),
    );
  });

  it('reports an unknown node kind rather than crashing on it', () => {
    const alien: Graph = { nodes: [{ id: 'x', kind: 'not_a_kind', config: {}, inputs: [] }] };
    expect(validateGraph(alien, KINDS).map((i) => i.message)).toContainEqual(
      expect.stringMatching(/Unknown node type/),
    );
  });

  it('collects every problem rather than stopping at the first', () => {
    // The server raises on the first failure, which is right for an API and wrong for a
    // canvas where the user wants to see everything still to fix.
    const broken: Graph = { nodes: [{ id: 'a', kind: 'serp', config: {}, inputs: [] }] };
    expect(validateGraph(broken, KINDS).length).toBeGreaterThan(1);
  });
});

describe('addNode', () => {
  it('generates a readable, non-colliding id', () => {
    const first = addNode(chain, KINDS.research, { x: 0, y: 0 });
    expect(first.nodeId).toBe('research_1');
    expect(addNode(first.graph, KINDS.research, { x: 0, y: 0 }).nodeId).toBe('research_2');
  });

  it('never gives a source node inputs, even when offered them', () => {
    const { graph } = addNode(chain, KINDS.serp, { x: 0, y: 0 }, ['a']);
    expect(graph.nodes[graph.nodes.length - 1].inputs).toEqual([]);
  });

  it('accepts inputs for a node that takes them', () => {
    const { graph, nodeId } = addNode(chain, KINDS.research, { x: 0, y: 0 }, ['a']);
    expect(inputsOf(graph, nodeId)).toEqual(['a']);
  });

  it('starts a new node from its schema defaults', () => {
    expect(defaultConfig(KINDS.serp)).toEqual({ size: 10 });
  });
});

describe('nextNodeId', () => {
  it('starts at 1 for a kind not yet used', () => {
    expect(nextNodeId(chain, 'enroll')).toBe('enroll_1');
  });

  it('skips ids already taken', () => {
    const taken: Graph = { nodes: [{ id: 'enroll_1', kind: 'enroll', config: {}, inputs: [] }] };
    expect(nextNodeId(taken, 'enroll')).toBe('enroll_2');
  });
});

describe('autoLayout', () => {
  const y = (graph: Graph, id: string) => graph.nodes.find((n) => n.id === id)?.position?.y ?? -1;
  const x = (graph: Graph, id: string) => graph.nodes.find((n) => n.id === id)?.position?.x ?? -1;

  it('places each step below the one that feeds it', () => {
    const laid = autoLayout(chain);
    expect(y(laid, 'a')).toBeLessThan(y(laid, 'b'));
    expect(y(laid, 'b')).toBeLessThan(y(laid, 'c'));
    expect(y(laid, 'c')).toBeLessThan(y(laid, 'd'));
  });

  it('puts siblings side by side and the join below both', () => {
    const laid = autoLayout(diamond);
    expect(y(laid, 'l')).toBe(y(laid, 'm'));
    expect(x(laid, 'l')).not.toBe(x(laid, 'm'));
    expect(y(laid, 'j')).toBeGreaterThan(y(laid, 'l'));
  });

  it('gives a position to every node, including ones that had none', () => {
    const unpositioned: Graph = { nodes: chain.nodes.map(({ ...n }) => n) };
    const laid = autoLayout(unpositioned);
    expect(laid.nodes.every((n) => n.position !== undefined)).toBe(true);
  });
});
