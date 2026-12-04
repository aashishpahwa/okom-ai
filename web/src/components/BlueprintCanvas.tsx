/**
 * The campaign flowchart.
 *
 * Renders whatever graph the agent produced, using the node registry for titles and
 * categories — so a campaign shape nobody anticipated still draws correctly, and adding a
 * node kind on the server needs no change here.
 *
 * Two modes. Read-only it doubles as the run monitor: a step is painted lime while it
 * works, periwinkle while it waits for a person, ink once it is done, and the edges
 * between steps carry the count that flowed along them, so a finished run reads as a
 * funnel without opening anything. Editable, it is a direct-manipulation editor — drag to
 * move, drag a handle to connect, drop from the palette to add, Delete to remove.
 *
 * The viewport is a page, not a map: it opens at a legible size on the first step, the
 * wheel scrolls, and ⌘ or Ctrl with the wheel zooms. While a run is live the canvas keeps
 * the working step in frame, until you pan away; the pill takes you back, and says which
 * of the two it is doing.
 *
 * The agent and the user edit the same artefact. Nothing here is a separate "manual mode":
 * a graph you dragged into shape is the same versioned blueprint the architect writes, so
 * you can hand it back to the agent and keep talking about it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactFlow, {
  Background,
  Handle,
  Position,
  ReactFlowProvider,
  useReactFlow,
  useStore,
  useViewport,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
  type OnNodesChange,
} from 'reactflow';
import 'reactflow/dist/style.css';
import {
  AlertCircle,
  Check,
  Locate,
  Maximize,
  Minus,
  PauseCircle,
  Plus,
  UserCheck,
  Workflow,
  X,
} from 'lucide-react';
import type { Graph, NodeKind, NodeRun } from '@/lib/api';
import { categoryLabel, iconFor, ordinals, summarise } from '@/lib/nodes';
import { DRAG_MIME } from '@/components/NodePalette';
import { cx } from '@/components/ui';
import { CARD_HEIGHT, CARD_WIDTH, cardOffScreen, positionOf } from '@/lib/canvasView';
import type { LucideIcon } from 'lucide-react';

/** Card geometry and the position fallback live in one place; re-exported for importers. */
export { CARD_HEIGHT, CARD_WIDTH } from '@/lib/canvasView';

type NodeData = {
  title: string;
  kind: string;
  category: string;
  ordinal: number;
  icon: LucideIcon;
  summary: string;
  price: string;
  blocking: boolean;
  run?: NodeRun;
  /** What the agent is doing on this step right now, from the run log. */
  liveNote?: string;
  /**
   * People this step finished holding for a yes. A sending step that enrolled fourteen
   * people and emailed none of them is not done, it is waiting for you, so it says so.
   */
  awaiting?: number;
  selected?: boolean;
  editable?: boolean;
  invalid?: boolean;
  takesInput?: boolean;
  terminal?: boolean;
  onDelete?: (nodeId: string) => void;
};

type Fill = 'idle' | 'live' | 'waiting' | 'done' | 'failed' | 'skipped';

function fillFor(status?: string): Fill {
  if (status === 'running') return 'live';
  if (status === 'waiting') return 'waiting';
  if (status === 'completed') return 'done';
  if (status === 'failed') return 'failed';
  if (status === 'skipped') return 'skipped';
  return 'idle';
}

/*
  A step's colour is its state and nothing else. Lime means it is working right now,
  periwinkle that it is stopped until you look, ink that it is done. A step that has not
  run yet is paper, whatever its category: the category is said in the eyebrow.
*/
const FILL_CLASS: Record<Fill, string> = {
  idle: 'bg-surface border-line text-ink hover:border-line-strong',
  live: 'bg-lime border-ink text-ink',
  waiting: 'bg-peri border-ink text-ink',
  done: 'bg-ink border-ink text-canvas',
  failed: 'bg-surface border-critical text-ink',
  skipped: 'bg-surface border-line text-ink opacity-60',
};

function StatusMark({ fill, invalid }: { fill: Fill; invalid?: boolean }) {
  if (invalid) return <AlertCircle size={14} className="text-critical" />;
  if (fill === 'live') {
    return (
      <span className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em]">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-ink" />
        live
      </span>
    );
  }
  if (fill === 'waiting') return <UserCheck size={14} />;
  if (fill === 'done') return <Check size={14} />;
  if (fill === 'failed') return <AlertCircle size={14} className="text-critical" />;
  if (fill === 'skipped') return <PauseCircle size={14} className="opacity-60" />;
  return null;
}

function Footer({ data, fill }: { data: NodeData; fill: Fill }) {
  const run = data.run;
  if (fill === 'live' && run) {
    return (
      <>
        <span className="min-w-0 truncate">{data.liveNote || 'working'}</span>
        {run.leads_in > 0 && <span className="shrink-0 opacity-60">{run.leads_in} in</span>}
      </>
    );
  }
  if (fill === 'waiting' && run) {
    return (
      <>
        <span>waiting for you</span>
        {data.awaiting ? (
          <span className="opacity-60">{data.awaiting} to approve</span>
        ) : (
          run.leads_in > 0 && <span className="opacity-60">{run.leads_in} to review</span>
        )}
      </>
    );
  }
  if (fill === 'done' && run) {
    return (
      <>
        <span>
          {data.takesInput === false ? `${run.leads_out} found` : `${run.leads_in} in → ${run.leads_out} out`}
        </span>
      </>
    );
  }
  if (fill === 'failed' && run) {
    return <span className="truncate text-critical">{run.error || 'failed'}</span>;
  }
  if (fill === 'skipped') return <span>skipped</span>;
  return (
    <>
      <span className="opacity-60">{data.price}</span>
      {data.blocking && <span className="opacity-60">stops for you</span>}
    </>
  );
}

function CampaignNode({ id, data }: NodeProps<NodeData>) {
  const fill =
    data.awaiting && data.run?.status === 'completed' ? 'waiting' : fillFor(data.run?.status);
  const Icon = data.icon;
  const onInk = fill === 'done';

  return (
    <div
      style={{ width: CARD_WIDTH, minHeight: CARD_HEIGHT }}
      className={cx(
        'group relative flex flex-col rounded-2xl border-[1.5px] transition-colors duration-500',
        FILL_CLASS[fill],
        data.selected && 'ring-2 ring-ink ring-offset-2 ring-offset-canvas',
        data.invalid && !data.selected && 'border-critical',
      )}
    >
      {/* A source takes no input, so it gets no inbound handle to drag onto — the shape
          of the card teaches the rule before the validator has to state it. */}
      {data.takesInput !== false && (
        <Handle
          type="target"
          position={Position.Top}
          className={cx(
            '!h-2.5 !w-2.5 !border-2 !border-canvas',
            data.editable ? '!bg-ink' : '!bg-line-strong',
          )}
        />
      )}

      {data.editable && data.onDelete && (
        <button
          onClick={(event) => {
            event.stopPropagation();
            data.onDelete?.(id);
          }}
          aria-label={`Delete ${data.title}`}
          className="absolute right-2 top-2 z-10 rounded-full p-1 opacity-0 transition-opacity hover:text-critical focus-visible:opacity-100 group-hover:opacity-100"
        >
          <X size={13} />
        </button>
      )}

      <div className="flex items-center justify-between gap-2 px-4 pt-3">
        <span className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.14em] opacity-60">
          <Icon size={12} />/{String(data.ordinal).padStart(2, '0')} {categoryLabel(data.category)}
        </span>
        <StatusMark fill={fill} invalid={data.invalid} />
      </div>

      <div className="px-4 pb-3 pt-1.5">
        <div className="font-display text-[17px] font-medium leading-[1.15] tracking-[-0.02em]">
          {data.title}
        </div>
        {data.summary && (
          <div className="mt-1 truncate text-xs leading-snug opacity-70">{data.summary}</div>
        )}
      </div>

      <div
        className={cx(
          'mt-auto flex items-center justify-between gap-3 border-t px-4 py-2 font-mono text-[11px]',
          onInk ? 'border-canvas/20' : 'border-ink/10',
        )}
      >
        <Footer data={data} fill={fill} />
      </div>

      {/* A terminal node ends the campaign, so nothing may follow it. */}
      {!data.terminal && (
        <Handle
          type="source"
          position={Position.Bottom}
          className={cx(
            '!h-2.5 !w-2.5 !border-2 !border-canvas',
            data.editable ? '!bg-ink' : '!bg-line-strong',
          )}
        />
      )}
    </div>
  );
}

type EdgeData = {
  editable?: boolean;
  onDelete?: (id: string) => void;
  /** Leads that flowed along this edge on the last run. */
  count?: number;
  /** The parent has finished, so this edge has carried its leads. */
  done?: boolean;
  /** The child is working right now. */
  live?: boolean;
};

/**
 * An edge that says what passed along it, and that you can remove.
 *
 * React Flow's default edge has no affordance for deletion, and "select it, then press
 * Delete" is not discoverable. This puts a small ✕ at the midpoint on hover while editing,
 * and the lead count there once a run has been through.
 */
function FlowEdge({ id, sourceX, sourceY, targetX, targetY, data }: EdgeProps<EdgeData>) {
  const midX = (sourceX + targetX) / 2;
  const midY = (sourceY + targetY) / 2;
  const path = `M${sourceX},${sourceY} C${sourceX},${midY} ${targetX},${midY} ${targetX},${targetY}`;
  const stroke = data?.done || data?.live ? 'var(--ink)' : 'var(--line-strong)';

  return (
    <g className="group">
      <path
        d={path}
        fill="none"
        stroke={stroke}
        strokeWidth={data?.done || data?.live ? 2 : 1.5}
        strokeDasharray={data?.live ? '6 6' : undefined}
        className={data?.live ? 'animate-[dash_1s_linear_infinite]' : undefined}
      />
      <path d={path} fill="none" strokeWidth={16} stroke="transparent" />
      {data?.editable ? (
        <foreignObject x={midX - 9} y={midY - 9} width={18} height={18} className="overflow-visible">
          <button
            onClick={(event) => {
              event.stopPropagation();
              data.onDelete?.(id);
            }}
            aria-label="Remove connection"
            className="flex h-[18px] w-[18px] items-center justify-center rounded-full border border-line bg-surface text-ink-subtle opacity-0 transition-opacity hover:border-critical hover:text-critical group-hover:opacity-100"
          >
            <X size={10} />
          </button>
        </foreignObject>
      ) : (
        data?.done &&
        data.count !== undefined && (
          <foreignObject x={midX - 32} y={midY - 10} width={64} height={20} className="overflow-visible">
            <div className="flex justify-center">
              <span className="rounded-full border border-ink bg-canvas px-2 py-0.5 font-mono text-[10px] leading-none text-ink">
                {data.count}
              </span>
            </div>
          </foreignObject>
        )
      )}
    </g>
  );
}

const nodeTypes = { campaign: CampaignNode };
const edgeTypes = { flow: FlowEdge };

function priceFor(kind?: NodeKind): string {
  if (!kind) return '';
  if (kind.cost_per_lead > 0) return `${kind.cost_per_lead} per lead`;
  if (kind.cost_flat > 0) return `${kind.cost_flat} flat`;
  return 'free';
}

export type CanvasProps = {
  graph: Graph;
  kinds: NodeKind[];
  nodeRuns?: NodeRun[];
  /** The newest line of the run log per node, shown on the working card. */
  liveNotes?: Record<string, string>;
  /** The step the run is on; the canvas keeps it in view while following. */
  focusNodeId?: string | null;
  /** People each finished sending step is holding for a yes, by node id. */
  awaiting?: Record<string, number>;
  running?: boolean;
  selectedId?: string | null;
  onSelect?: (nodeId: string) => void;
  /** Editing handlers. `editable` without these makes the canvas inert rather than broken. */
  editable?: boolean;
  invalidNodeIds?: Set<string>;
  onMove?: (nodeId: string, position: { x: number; y: number }) => void;
  onConnectNodes?: (source: string, target: string) => void;
  onDisconnect?: (source: string, target: string) => void;
  onDeleteNode?: (nodeId: string) => void;
  onDropKind?: (kindName: string, position: { x: number; y: number }) => void;
};

export function BlueprintCanvas(props: CanvasProps) {
  // React Flow needs its provider to expose the viewport, which the drop handler uses to
  // turn a screen coordinate into a canvas one.
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}

function Canvas({
  graph,
  kinds,
  nodeRuns = [],
  liveNotes = {},
  focusNodeId = null,
  awaiting,
  running = false,
  selectedId,
  onSelect,
  editable = false,
  invalidNodeIds,
  onMove,
  onConnectNodes,
  onDisconnect,
  onDeleteNode,
  onDropKind,
}: CanvasProps) {
  const { screenToFlowPosition, setViewport } = useReactFlow();
  const wrapper = useRef<HTMLDivElement>(null);
  const [dragOver, setDragOver] = useState(false);
  const [follow, setFollow] = useState(true);

  const kindsByName = useMemo(() => Object.fromEntries(kinds.map((k) => [k.kind, k])), [kinds]);
  const runsByNode = useMemo(
    () => Object.fromEntries(nodeRuns.map((r) => [r.node_id, r])),
    [nodeRuns],
  );
  const order = useMemo(() => ordinals(graph.nodes), [graph]);

  const nodes: Node<NodeData>[] = useMemo(
    () =>
      graph.nodes.map((node, index) => {
        const kind = kindsByName[node.kind];
        const category = kind?.category ?? 'enrich';
        return {
          id: node.id,
          type: 'campaign',
          position: positionOf(node, index),
          draggable: editable,
          data: {
            title: kind?.title ?? node.kind,
            kind: node.kind,
            category,
            ordinal: order[node.id] ?? index + 1,
            icon: iconFor(node.kind, category),
            summary: summarise(node.kind, node.config || {}),
            price: priceFor(kind),
            blocking: Boolean(kind?.blocking),
            run: runsByNode[node.id],
            liveNote: liveNotes[node.id],
            awaiting: awaiting?.[node.id],
            selected: selectedId === node.id,
            editable,
            invalid: invalidNodeIds?.has(node.id),
            takesInput: kind?.takes_input,
            terminal: kind?.terminal,
            onDelete: onDeleteNode,
          },
        };
      }),
    [graph, kindsByName, order, runsByNode, liveNotes, awaiting, selectedId, editable, invalidNodeIds, onDeleteNode],
  );

  const edges: Edge<EdgeData>[] = useMemo(
    () =>
      graph.nodes.flatMap((node) =>
        (node.inputs || []).map((parent) => {
          const parentRun = runsByNode[parent];
          const childRun = runsByNode[node.id];
          return {
            id: `${parent}->${node.id}`,
            source: parent,
            target: node.id,
            type: 'flow',
            data: {
              editable,
              count: parentRun?.status === 'completed' ? parentRun.leads_out : undefined,
              done: parentRun?.status === 'completed',
              live: childRun?.status === 'running',
              onDelete: (id: string) => {
                const [source, target] = id.split('->');
                onDisconnect?.(source, target);
              },
            },
          };
        }),
      ),
    [graph, runsByNode, editable, onDisconnect],
  );

  // ── Viewport ──

  /**
   * Open on the first step at a legible size, rather than shrinking the whole graph to
   * fit. A ten-step campaign fitted to a laptop screen is a column of unreadable cards;
   * the rest is one scroll away.
   */
  const fitStart = useCallback(
    (duration = 0) => {
      const box = wrapper.current?.getBoundingClientRect();
      if (!box || !graph.nodes.length) return;
      const placed = graph.nodes.map(positionOf);
      const xs = placed.map((p) => p.x);
      const ys = placed.map((p) => p.y);
      const minX = Math.min(...xs);
      const minY = Math.min(...ys);
      const width = Math.max(...xs) - minX + CARD_WIDTH;
      const height = Math.max(...ys) - minY + CARD_HEIGHT;
      const zoom = Math.max(0.55, Math.min(1, (box.width - 64) / width));
      const x = (box.width - width * zoom) / 2 - minX * zoom;
      const fits = height * zoom + 64 <= box.height;
      const y = fits ? (box.height - height * zoom) / 2 - minY * zoom : 40 - minY * zoom;
      setViewport({ x, y, zoom }, { duration });
    },
    [graph, setViewport],
  );

  // Refit when the set of steps changes under a reader (the agent redrew the flow), never
  // while someone is editing: a viewport that jumps mid-drag is worse than one that stays.
  const shape = graph.nodes.map((n) => n.id).join('|');
  const shapeSeen = useRef(shape);
  useEffect(() => {
    if (editable || shape === shapeSeen.current) return;
    shapeSeen.current = shape;
    fitStart(400);
  }, [shape, editable, fitStart]);

  // A run that starts turns following on; it stays on until the person pans away.
  const wasRunning = useRef(running);
  useEffect(() => {
    if (running && !wasRunning.current) setFollow(true);
    wasRunning.current = running;
  }, [running]);

  /** Glide the view to one card, a little closer than reading size: this is the one to watch. */
  const centerOn = useCallback(
    (position: { x: number; y: number }, duration: number) => {
      const box = wrapper.current?.getBoundingClientRect();
      if (!box) return;
      const zoom = 1.1;
      setViewport(
        {
          x: box.width / 2 - (position.x + CARD_WIDTH / 2) * zoom,
          y: box.height / 2 - (position.y + CARD_HEIGHT / 2) * zoom,
          zoom,
        },
        { duration },
      );
    },
    [setViewport],
  );

  // React Flow ignores viewport calls made before it has measured itself, so the first
  // move waits for `onInit`; after that, every change of step glides the view over.
  const [ready, setReady] = useState(false);

  const focusPosition = useMemo(() => {
    const index = graph.nodes.findIndex((n) => n.id === focusNodeId);
    return index < 0 ? null : positionOf(graph.nodes[index], index);
  }, [graph, focusNodeId]);

  /**
   * Is the step being followed actually on screen? Read from React Flow's own transform,
   * so it stays true through a pan, a zoom, a window resize and the run log opening
   * underneath. Following used to be a one-shot on each change of step: anything that
   * moved the viewport in between left the pill lit over an empty canvas, and, because
   * the pill only offered itself when following was off, there was no way back until the
   * run reached the next step -- which on a step that takes five minutes is five minutes
   * of watching a dot grid.
   */
  const focusOffScreen = useStore((state) =>
    focusPosition ? cardOffScreen(focusPosition, state.transform, state) : false,
  );

  // Clicking the pill while it already says "following" is how someone asks to be taken
  // back, so it has to move the view even when nothing about the run has changed.
  const [recenters, setRecenters] = useState(0);

  // The run moved on, or the person asked to be taken back: glide over.
  useEffect(() => {
    if (!ready || !follow || !focusPosition || editable) return;
    const frame = requestAnimationFrame(() => centerOn(focusPosition, 700));
    return () => cancelAnimationFrame(frame);
    // Keyed on the step's id rather than its position, so a poll that hands back an equal
    // graph does not restart the glide. `recenters` is the pill being clicked.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, follow, focusNodeId, recenters, editable, centerOn]);

  // And whatever else moved the view, following means the step stays in frame.
  useEffect(() => {
    if (!ready || !follow || !focusPosition || editable || !focusOffScreen) return;
    const frame = requestAnimationFrame(() => centerOn(focusPosition, 700));
    return () => cancelAnimationFrame(frame);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ready, follow, focusOffScreen, editable, centerOn]);

  // Position is the only node change worth writing back. Selection and dimension changes
  // are React Flow's own bookkeeping, and recording them would fill the undo history with
  // steps that change nothing the user can see.
  const onNodesChange = useCallback<OnNodesChange>(
    (changes) => {
      if (!editable || !onMove) return;
      for (const change of changes) {
        if (change.type === 'position' && change.position) {
          onMove(change.id, change.position);
        }
      }
    },
    [editable, onMove],
  );

  const onDrop = useCallback(
    (event: React.DragEvent) => {
      event.preventDefault();
      setDragOver(false);
      const kindName = event.dataTransfer.getData(DRAG_MIME);
      if (!kindName || !onDropKind) return;
      onDropKind(kindName, screenToFlowPosition({ x: event.clientX, y: event.clientY }));
    },
    [onDropKind, screenToFlowPosition],
  );

  // Delete and Backspace remove the selected node. Guarded on the event target, so the key
  // does not eat a character out of a config field or the architect chat.
  useEffect(() => {
    if (!editable || !onDeleteNode || !selectedId) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Delete' && event.key !== 'Backspace') return;
      const target = event.target as HTMLElement | null;
      if (target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName)) return;
      if (target?.isContentEditable) return;
      event.preventDefault();
      onDeleteNode(selectedId);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [editable, onDeleteNode, selectedId]);

  const dropHandlers = editable
    ? {
        onDragOver: (event: React.DragEvent) => {
          event.preventDefault();
          event.dataTransfer.dropEffect = 'move';
          setDragOver(true);
        },
        onDragLeave: () => setDragOver(false),
        onDrop,
      }
    : {};

  if (!graph.nodes.length) {
    return (
      <div
        {...dropHandlers}
        className={cx(
          'flex h-full items-center justify-center p-6 text-center transition-colors',
          dragOver && 'bg-peri/40',
        )}
      >
        <div className="max-w-xs">
          <div className="mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-peri text-ink">
            <Workflow size={18} />
          </div>
          <p className="text-sm font-medium text-ink">Nothing designed yet</p>
          <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
            {editable
              ? 'Drag a source step from the library to start building, or ask the agent to design it for you.'
              : 'Tell the agent what you are trying to do and the flow appears here. You can then ask for changes in plain language, or edit it yourself.'}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div
      ref={wrapper}
      {...dropHandlers}
      className={cx('relative h-full w-full transition-colors', dragOver && 'bg-peri/40')}
    >
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodesChange={onNodesChange}
        onNodeClick={(_, node) => onSelect?.(node.id)}
        onConnect={(connection) => {
          if (connection.source && connection.target) {
            onConnectNodes?.(connection.source, connection.target);
          }
        }}
        onInit={() => {
          // A page opened mid-run goes straight to the working step; otherwise the top.
          if (!(follow && focusPosition && !editable)) fitStart();
          setReady(true);
        }}
        // A pan the person made, not one we made: stop following the run.
        onMoveStart={(event) => {
          if (event) setFollow(false);
        }}
        panOnScroll
        zoomOnScroll={false}
        zoomActivationKeyCode={['Meta', 'Control']}
        minZoom={0.4}
        maxZoom={1.6}
        proOptions={{ hideAttribution: true }}
        nodesDraggable={editable}
        nodesConnectable={editable}
        elementsSelectable
        // Deletion is handled above, with a guard for text fields. React Flow's built-in
        // key would delete a node while the user was editing that node's config.
        deleteKeyCode={null}
      >
        <Background color="var(--line-strong)" gap={24} size={1} />
      </ReactFlow>

      <CanvasControls
        onFit={() => fitStart(300)}
        running={running && !editable && Boolean(focusNodeId)}
        following={follow}
        onFollow={() => {
          setFollow(true);
          setRecenters((n) => n + 1);
        }}
      />

      <p className="pointer-events-none absolute bottom-4 left-4 hidden font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle sm:block">
        scroll to move · ⌘ scroll to zoom · click a step
      </p>
    </div>
  );
}

/** Zoom and fit, in the house style rather than React Flow's, plus the follow toggle. */
function CanvasControls({
  onFit,
  running,
  following,
  onFollow,
}: {
  onFit: () => void;
  running: boolean;
  following: boolean;
  onFollow: () => void;
}) {
  const { zoomIn, zoomOut } = useReactFlow();
  const { zoom } = useViewport();
  const button =
    'flex h-8 items-center justify-center px-2.5 text-ink-muted transition-colors hover:bg-surface-hover hover:text-ink';

  return (
    <div className="absolute bottom-4 right-4 flex items-center gap-2">
      {running && (
        <button
          onClick={onFollow}
          aria-pressed={following}
          // Clickable while following too: it takes you back to the working step. A
          // control that disappears once it is on is no use to someone who has lost
          // the run.
          title={following ? 'Go to the working step' : 'Follow the run'}
          className={cx(
            'flex h-8 items-center gap-1.5 rounded-full border px-3 font-mono text-[10px] uppercase tracking-[0.14em] transition-colors',
            following
              ? 'border-ink bg-lime text-ink hover:brightness-95'
              : 'border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink',
          )}
        >
          <Locate size={12} />
          {following ? 'following' : 'follow the run'}
        </button>
      )}
      <div className="flex items-center overflow-hidden rounded-full border border-line bg-surface font-mono text-[11px]">
        <button onClick={() => zoomOut({ duration: 150 })} aria-label="Zoom out" className={button}>
          <Minus size={13} />
        </button>
        <button onClick={onFit} aria-label="Reset the view" className={cx(button, 'min-w-[3.25rem]')}>
          {Math.round(zoom * 100)}%
        </button>
        <button onClick={() => zoomIn({ duration: 150 })} aria-label="Zoom in" className={button}>
          <Plus size={13} />
        </button>
        <button onClick={onFit} aria-label="Fit the flow" className={cx(button, 'border-l border-line')}>
          <Maximize size={13} />
        </button>
      </div>
    </div>
  );
}
