/**
 * Hand editing for a campaign flow.
 *
 * The backend has always accepted a user-authored blueprint — `PUT /blueprint` validates
 * it against the node registry and stores it as a new version, exactly like the agent's.
 * The canvas simply never offered a way to produce one, so a campaign was take-it-or-
 * describe-it-again: if the agent put the filter in the wrong place, your only recourse
 * was to explain that in prose and hope.
 *
 * The model is n8n's, with one deliberate difference. There is no separate "manual mode":
 * you are editing the same versioned artefact the architect writes, so you can drag a node
 * into place, save it, and carry on talking to the agent about the result. Every edit is a
 * new version, and nothing is destructive — the previous blueprint is still on record.
 *
 * Interactions, in the order people reach for them:
 *   drag from the library, or click a step to drop it in
 *   drag a handle to another node's handle to connect
 *   hover an edge and click ✕ to disconnect
 *   click a node to configure it in the side panel
 *   Delete or the node's ✕ to remove it (children reconnect to its parents)
 *   ⌘Z / ⇧⌘Z to undo and redo
 */
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  AlertCircle,
  LayoutGrid,
  Pencil,
  Plus,
  Redo2,
  Save,
  Sparkles,
  Undo2,
  X,
} from 'lucide-react';
import { api, type Graph, type NodeKind } from '@/lib/api';
import { errorMessage, usePoll, useQuery } from '@/lib/useApi';
import { num } from '@/lib/format';
import {
  addNode,
  autoLayout,
  canConnect,
  connect,
  disconnect,
  moveNode,
  removeNode,
  updateConfig,
  validateGraph,
  type Issue,
} from '@/lib/graphEdit';
import { useHistory } from '@/lib/useHistory';
import { BlueprintCanvas } from '@/components/BlueprintCanvas';
import { NodePalette } from '@/components/NodePalette';
import { NodeConfigForm } from '@/components/NodeConfigForm';
import { NodeInspector, StepDetail } from '@/components/NodeInspector';
import { RunActivity } from '@/components/RunActivity';
import { Button, IconButton, Modal, cx, useToast } from '@/components/ui';
import type { NodeRun } from '@/lib/api';

// The run log keeps pace with the worker while a run is live; the page itself polls
// every three seconds, and a search or a page read takes about that long.
const LOG_POLL_MS = 2500;

export function FlowEditor({
  workspaceId,
  campaignId,
  graph: serverGraph,
  kinds,
  nodeRuns,
  version,
  authoredBy,
  estimatedCredits = 0,
  runStatus = null,
  /** A running campaign pins the blueprint it started with, so edits are for the next run. */
  running,
  awaitingSend,
  onSaved,
}: {
  workspaceId: string;
  campaignId: string;
  graph: Graph;
  kinds: NodeKind[];
  nodeRuns: NodeRun[];
  version?: number;
  authoredBy?: 'agent' | 'user';
  estimatedCredits?: number;
  /** Status of the latest run, if there has been one. */
  runStatus?: string | null;
  running: boolean;
  /** People each sending step is holding for a yes, by node id. */
  awaitingSend?: Record<string, number>;
  onSaved: () => Promise<unknown>;
}) {
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  const history = useHistory<Graph>(serverGraph);
  const { present: graph, commit, reset, undo, redo, canUndo, canRedo } = history;

  // The version this editing session started from. Kept so we can tell "the user changed
  // it" apart from "the agent changed it underneath the user", which need opposite
  // handling and are indistinguishable from `dirty` alone.
  const [base, setBase] = useState<Graph>(serverGraph);

  const dirty = useMemo(() => !sameGraph(graph, base), [graph, base]);
  const agentMovedOn = useMemo(() => !sameGraph(serverGraph, base), [serverGraph, base]);

  const adopt = useCallback(
    (next: Graph) => {
      setBase(next);
      reset(next);
    },
    [reset],
  );

  // Take the server's version whenever it changes and we have nothing of our own at
  // stake. With unsaved edits we deliberately do NOT clobber them — the notice below
  // says the agent moved on and lets the user choose which version wins.
  useEffect(() => {
    if (!dirty) adopt(serverGraph);
    // Compared by value: the parent hands us a fresh object on every refetch poll, and
    // depending on identity would reset the graph out from under an active drag.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(serverGraph)]);

  const kindsByName = useMemo(
    () => Object.fromEntries(kinds.map((kind) => [kind.kind, kind])),
    [kinds],
  );

  const issues = useMemo(
    () => (editing ? validateGraph(graph, kindsByName) : []),
    [editing, graph, kindsByName],
  );
  const invalidNodeIds = useMemo(
    () => new Set(issues.map((issue) => issue.nodeId).filter(Boolean) as string[]),
    [issues],
  );

  // ── Editing operations ──

  const handleDrop = useCallback(
    (kindName: string, position: { x: number; y: number }) => {
      const kind = kindsByName[kindName];
      if (!kind) return;
      const { graph: next, nodeId } = addNode(graph, kind, position);
      commit(next);
      setSelected(nodeId);
    },
    [graph, kindsByName, commit],
  );

  const handleAddFromPalette = useCallback(
    (kind: NodeKind) => {
      // Dropped below the lowest node so it does not land on top of something, and
      // selected so the config panel opens on it straight away.
      const lowest = graph.nodes.reduce((max, node) => Math.max(max, node.position?.y ?? 0), 0);
      const { graph: next, nodeId } = addNode(graph, kind, { x: 400, y: lowest + 170 });
      commit(next);
      setSelected(nodeId);
    },
    [graph, commit],
  );

  const handleConnect = useCallback(
    (source: string, target: string) => {
      const verdict = canConnect(graph, kindsByName, source, target);
      if (!verdict.ok) {
        toast.error(verdict.reason ?? 'Those steps cannot be connected.');
        return;
      }
      commit(connect(graph, source, target));
    },
    [graph, kindsByName, commit, toast],
  );

  const handleDelete = useCallback(
    (nodeId: string) => {
      commit(removeNode(graph, nodeId));
      setSelected((current) => (current === nodeId ? null : current));
    },
    [graph, commit],
  );

  // Coalesced on the node id: a drag emits a position change per frame, and one undo
  // step per frame would make ⌘Z crawl the node back across the canvas.
  const handleMove = useCallback(
    (nodeId: string, position: { x: number; y: number }) =>
      commit(moveNode(graph, nodeId, position), `move:${nodeId}`),
    [graph, commit],
  );

  const handleConfig = useCallback(
    (nodeId: string, config: Record<string, unknown>) =>
      commit(updateConfig(graph, nodeId, config), `config:${nodeId}`),
    [graph, commit],
  );

  // ⌘Z / ⇧⌘Z, skipped while a text field has focus so the browser's own text undo works.
  useEffect(() => {
    if (!editing) return;
    const onKey = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'z') return;
      const target = event.target as HTMLElement | null;
      if (target && /^(INPUT|TEXTAREA)$/.test(target.tagName)) return;
      event.preventDefault();
      if (event.shiftKey) redo();
      else undo();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [editing, undo, redo]);

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      await api.saveBlueprint(workspaceId, campaignId, graph, 'Edited by hand');
      // Re-base before the refetch lands, so the graph we just saved is not mistaken for
      // someone else's change the moment the server echoes it back.
      setBase(graph);
      await onSaved();
      toast.success('Flow saved as a new version');
      setEditing(false);
      setPaletteOpen(false);
    } catch (err) {
      // The server validates too, and its message names the node and the rule — far more
      // useful than a generic failure, so it is shown verbatim.
      setSaveError(errorMessage(err, 'Could not save the flow'));
    } finally {
      setSaving(false);
    }
  }

  function discard() {
    adopt(serverGraph);
    setConfirmDiscard(false);
    setEditing(false);
    setPaletteOpen(false);
    setSelected(null);
  }

  const selectedNode = graph.nodes.find((node) => node.id === selected) ?? null;
  const selectedKind = selectedNode ? kindsByName[selectedNode.kind] : null;
  const selectedRun = nodeRuns.find((run) => run.node_id === selected);

  // ── The run, as it happens ──

  const hasRun = Boolean(runStatus);
  const activity = useQuery(
    () => api.campaignActivity(workspaceId, campaignId),
    [workspaceId, campaignId, runStatus],
    { enabled: hasRun },
  );
  usePoll(() => void activity.refetch(), LOG_POLL_MS, hasRun && running);

  // What the run has let go so far, grouped by step and reason. Same cadence as the log:
  // a step records each drop as it decides, so this moves while the canvas does.
  const dropped = useQuery(
    () => api.campaignDropped(workspaceId, campaignId),
    [workspaceId, campaignId, runStatus],
    { enabled: hasRun },
  );
  usePoll(() => void dropped.refetch(), LOG_POLL_MS, hasRun && running);

  // The newest thing the agent did on each step, for the card that is working.
  const liveNotes = useMemo(() => {
    const notes: Record<string, string> = {};
    for (const item of activity.data?.items ?? []) {
      if (item.kind !== 'call' || notes[item.node_id]) continue;
      notes[item.node_id] = item.detail || item.title.toLowerCase();
    }
    return notes;
  }, [activity.data]);

  // Where the run is: the step working now, else the one waiting for a person, else
  // (a run that has just started) the first step, so the canvas has somewhere to go.
  const focusNodeId = useMemo(() => {
    // Only a step that is actually on the canvas. A run pins the blueprint version it
    // started with, so `node_runs` can name a step the version on screen does not have,
    // and following something that is not drawn looks exactly like following nothing.
    const drawn = new Set(graph.nodes.map((node) => node.id));
    const byStatus = (status: string) =>
      nodeRuns.find((run) => run.status === status && drawn.has(run.node_id))?.node_id;
    return (
      byStatus('running') ??
      byStatus('waiting') ??
      (running ? graph.nodes.find((node) => !(node.inputs ?? []).length)?.id : undefined) ??
      null
    );
  }, [nodeRuns, running, graph]);

  const stepsDone = nodeRuns.filter((run) => run.status === 'completed').length;
  const pauses = graph.nodes.filter((node) => kindsByName[node.kind]?.blocking).length;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <Toolbar
        editing={editing}
        dirty={dirty}
        saving={saving}
        canUndo={canUndo}
        canRedo={canRedo}
        version={version}
        authoredBy={authoredBy}
        steps={graph.nodes.length}
        pauses={pauses}
        estimatedCredits={estimatedCredits}
        running={running}
        stepsDone={stepsDone}
        focusTitle={
          focusNodeId ? kindsByName[graph.nodes.find((n) => n.id === focusNodeId)?.kind ?? '']?.title : undefined
        }
        issueCount={issues.length}
        paletteOpen={paletteOpen}
        onEdit={() => setEditing(true)}
        onTogglePalette={() => setPaletteOpen((open) => !open)}
        onUndo={undo}
        onRedo={redo}
        onTidy={() => commit(autoLayout(graph))}
        onSave={save}
        onCancel={() => (dirty ? setConfirmDiscard(true) : discard())}
      />

      {editing && running && (
        <Notice tone="caution">
          This campaign is running on version {version}. Saving creates a new version that
          the current run will not pick up. It applies the next time you run.
        </Notice>
      )}

      {/*
        The agent redrew the flow while the user had edits open. Silently keeping either
        side would lose work, so both are offered and the user picks.
      */}
      {agentMovedOn && dirty && (
        <Notice tone="caution">
          <span className="flex flex-wrap items-center gap-2">
            The agent redrew this flow while you were editing. Your unsaved changes are
            still on screen.
            <button
              onClick={() => adopt(serverGraph)}
              className="font-medium underline underline-offset-2 hover:text-ink"
            >
              Take the agent's version
            </button>
          </span>
        </Notice>
      )}

      {editing && issues.length > 0 && <IssueList issues={issues} onSelect={setSelected} />}
      {saveError && <Notice tone="critical">{saveError}</Notice>}

      <div className="flex min-h-0 flex-1">
        {editing && paletteOpen && (
          <NodePalette
            kinds={kinds}
            onAdd={handleAddFromPalette}
            onClose={() => setPaletteOpen(false)}
          />
        )}

        <div className="flex min-h-0 min-w-0 flex-1 flex-col">
          <div className="min-h-[320px] min-w-0 flex-1 bg-surface-sunken">
            <BlueprintCanvas
              graph={graph}
              kinds={kinds}
              nodeRuns={editing ? [] : nodeRuns}
              liveNotes={editing ? undefined : liveNotes}
              focusNodeId={editing ? null : focusNodeId}
              awaiting={editing ? undefined : awaitingSend}
              running={running}
              selectedId={selected}
              onSelect={(id) => setSelected((current) => (current === id ? null : id))}
              editable={editing}
              invalidNodeIds={invalidNodeIds}
              onMove={handleMove}
              onConnectNodes={handleConnect}
              onDisconnect={(source, target) => commit(disconnect(graph, source, target))}
              onDeleteNode={handleDelete}
              onDropKind={handleDrop}
            />
          </div>
          {!editing && hasRun && (
            <RunActivity
              activity={activity.data}
              dropped={dropped.data}
              running={running}
              awaiting={Object.values(awaitingSend ?? {}).reduce((sum, count) => sum + count, 0)}
              onSelectNode={setSelected}
            />
          )}
        </div>

        {/*
          One slot, three panels. Editing, it configures the selected step. Not editing,
          it shows what that step did on the last run, or, for a step that has not run,
          how it is set up. Same click, and the question you are asking differs.
        */}
        {selected && editing && selectedNode && selectedKind && (
          <ConfigPanel
            kind={selectedKind}
            nodeId={selectedNode.id}
            config={selectedNode.config ?? {}}
            onChange={(config) => handleConfig(selectedNode.id, config)}
            onDelete={() => handleDelete(selectedNode.id)}
            onClose={() => setSelected(null)}
          />
        )}
        {selected && !editing && selectedNode && (
          selectedRun && selectedRun.status !== 'pending' ? (
            <NodeInspector
              workspaceId={workspaceId}
              campaignId={campaignId}
              nodeId={selected}
              title={selectedKind?.title}
              onClose={() => setSelected(null)}
            />
          ) : (
            <StepDetail
              node={selectedNode}
              kind={selectedKind ?? undefined}
              onClose={() => setSelected(null)}
            />
          )
        )}
      </div>

      {confirmDiscard && (
        <Modal
          title="Discard your changes?"
          width="sm"
          description="The flow goes back to the last saved version. This cannot be undone."
          onClose={() => setConfirmDiscard(false)}
          footer={
            <>
              <Button onClick={() => setConfirmDiscard(false)}>Keep editing</Button>
              <Button variant="danger" onClick={discard}>
                Discard
              </Button>
            </>
          }
        />
      )}
    </div>
  );
}

function Toolbar({
  editing,
  dirty,
  saving,
  canUndo,
  canRedo,
  version,
  authoredBy,
  steps,
  pauses,
  estimatedCredits,
  running,
  stepsDone,
  focusTitle,
  issueCount,
  paletteOpen,
  onEdit,
  onTogglePalette,
  onUndo,
  onRedo,
  onTidy,
  onSave,
  onCancel,
}: {
  editing: boolean;
  dirty: boolean;
  saving: boolean;
  canUndo: boolean;
  canRedo: boolean;
  version?: number;
  authoredBy?: 'agent' | 'user';
  steps: number;
  pauses: number;
  estimatedCredits: number;
  running: boolean;
  stepsDone: number;
  focusTitle?: string;
  issueCount: number;
  paletteOpen: boolean;
  onEdit: () => void;
  onTogglePalette: () => void;
  onUndo: () => void;
  onRedo: () => void;
  onTidy: () => void;
  onSave: () => void;
  onCancel: () => void;
}) {
  if (!editing) {
    const facts = running
      ? [
          `step ${Math.min(stepsDone + 1, steps)} of ${steps}`,
          focusTitle ?? '',
        ]
      : [
          authoredBy === 'user' ? 'edited by hand' : 'designed by the agent',
          `${steps} step${steps === 1 ? '' : 's'}`,
          pauses ? `stops for you ${pauses === 1 ? 'once' : `${pauses} times`}` : '',
          estimatedCredits > 0 ? `about ${num(estimatedCredits)} credits` : '',
        ];
    return (
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-line px-4 py-2 sm:px-6">
        {version ? (
          <span
            className={cx(
              'inline-flex h-6 items-center rounded-md px-2 font-mono text-[10px] uppercase tracking-[0.14em]',
              running ? 'bg-lime text-ink' : 'bg-ink text-canvas',
            )}
          >
            {running && <span className="mr-1.5 h-1.5 w-1.5 animate-pulse rounded-full bg-ink" />}
            {running ? 'running' : `v${version}`}
          </span>
        ) : (
          <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
            no version yet
          </span>
        )}
        <span className="min-w-0 flex-1 truncate text-xs text-ink-muted">
          {facts.filter(Boolean).join(' · ')}
        </span>
        <Button size="sm" icon={<Pencil size={13} />} onClick={onEdit}>
          Edit flow
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-line bg-surface px-4 py-2 sm:px-6">
      <Button
        size="sm"
        variant={paletteOpen ? 'primary' : 'secondary'}
        icon={<Plus size={13} />}
        onClick={onTogglePalette}
      >
        Add step
      </Button>

      <div className="flex items-center gap-0.5">
        <IconButton
          label="Undo"
          size="sm"
          icon={<Undo2 size={14} />}
          disabled={!canUndo}
          onClick={onUndo}
        />
        <IconButton
          label="Redo"
          size="sm"
          icon={<Redo2 size={14} />}
          disabled={!canRedo}
          onClick={onRedo}
        />
        <IconButton label="Tidy up the layout" size="sm" icon={<LayoutGrid size={14} />} onClick={onTidy} />
      </div>

      <span className="hidden text-2xs text-ink-subtle sm:inline">
        Drag between the dots to connect · <kbd className="kbd">⌫</kbd> removes a step
      </span>

      <div className="flex-1" />

      {dirty && <span className="text-2xs text-caution">Unsaved changes</span>}

      <Button size="sm" variant="ghost" icon={<X size={13} />} onClick={onCancel} disabled={saving}>
        Cancel
      </Button>
      <Button
        size="sm"
        variant="primary"
        icon={<Save size={13} />}
        loading={saving}
        disabled={!dirty || issueCount > 0}
        onClick={onSave}
        title={issueCount > 0 ? 'Fix the problems listed above first' : undefined}
      >
        Save flow
      </Button>
    </div>
  );
}

function IssueList({
  issues,
  onSelect,
}: {
  issues: Issue[];
  onSelect: (nodeId: string) => void;
}) {
  return (
    <div
      className="border-b px-4 py-2.5 sm:px-6"
      style={{ background: 'var(--caution-soft)', borderColor: 'var(--caution-soft)' }}
    >
      <div className="mb-1 flex items-center gap-1.5 text-xs font-medium" style={{ color: 'var(--caution)' }}>
        <AlertCircle size={13} />
        {issues.length === 1 ? 'One thing to fix' : `${issues.length} things to fix`} before this
        can be saved
      </div>
      <ul className="space-y-0.5">
        {issues.slice(0, 5).map((issue, index) => (
          <li key={index} className="text-xs text-ink-muted">
            {issue.nodeId ? (
              <button
                onClick={() => onSelect(issue.nodeId as string)}
                className="text-left hover:text-ink hover:underline"
              >
                {issue.message}
              </button>
            ) : (
              issue.message
            )}
          </li>
        ))}
        {issues.length > 5 && (
          <li className="text-xs text-ink-subtle">and {issues.length - 5} more</li>
        )}
      </ul>
    </div>
  );
}

function Notice({ tone, children }: { tone: 'caution' | 'critical'; children: React.ReactNode }) {
  return (
    <div
      className="flex items-start gap-2 border-b px-4 py-2.5 text-xs sm:px-6"
      style={{
        color: `var(--${tone})`,
        background: `var(--${tone}-soft)`,
        borderColor: `var(--${tone}-soft)`,
      }}
    >
      <AlertCircle size={13} className="mt-0.5 shrink-0" />
      <span className="text-ink-muted">{children}</span>
    </div>
  );
}

function ConfigPanel({
  kind,
  nodeId,
  config,
  onChange,
  onDelete,
  onClose,
}: {
  kind: NodeKind;
  nodeId: string;
  config: Record<string, unknown>;
  onChange: (config: Record<string, unknown>) => void;
  onDelete: () => void;
  onClose: () => void;
}) {
  return (
    <aside
      // Full width on a phone, where a 380px panel beside a canvas leaves neither usable.
      className={cx(
        'fixed inset-0 z-40 flex flex-col border-l border-line bg-surface',
        'lg:static lg:z-auto lg:w-[380px] lg:shrink-0',
      )}
    >
      <div className="flex items-start justify-between gap-3 border-b border-line px-4 py-3">
        <div className="min-w-0">
          <div className="truncate text-sm font-semibold text-ink">{kind.title}</div>
          <div className="mt-0.5 font-mono text-2xs text-ink-subtle">{nodeId}</div>
        </div>
        <IconButton label="Close" size="sm" icon={<X size={15} />} onClick={onClose} />
      </div>

      <div className="flex-1 overflow-auto px-4 py-4">
        <p className="mb-4 text-xs leading-relaxed text-ink-muted">{kind.description}</p>

        <NodeConfigForm kind={kind} config={config} onChange={onChange} />

        {kind.emits.length > 0 && (
          <div className="mt-6 border-t border-line pt-4">
            <div className="mb-1.5 text-2xs font-medium uppercase tracking-wide text-ink-subtle">
              Adds these fields to each lead
            </div>
            <div className="flex flex-wrap gap-1.5">
              {kind.emits.map((field) => (
                <span
                  key={field}
                  className="rounded border border-line bg-surface-sunken px-1.5 py-0.5 font-mono text-2xs text-ink-muted"
                >
                  {field}
                </span>
              ))}
            </div>
            <p className="mt-2 flex items-start gap-1.5 text-2xs leading-relaxed text-ink-subtle">
              <Sparkles size={11} className="mt-0.5 shrink-0" />
              Later steps can reference these with {'{{field}}'}, and they become columns in
              the lead table.
            </p>
          </div>
        )}
      </div>

      <div className="border-t border-line px-4 py-3">
        <Button variant="ghost" size="sm" className="text-critical" onClick={onDelete}>
          Remove this step
        </Button>
      </div>
    </aside>
  );
}

/**
 * Do two graphs describe the same flow?
 *
 * Compared by value rather than identity because the parent re-fetches on a poll and
 * hands over a fresh object every few seconds, which would otherwise read as a change on
 * every tick.
 */
function sameGraph(a: Graph, b: Graph): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}
