/**
 * Undo/redo for the flow editor.
 *
 * An editor without undo is one people are afraid to use, and fear is exactly what stops
 * anyone from touching a graph an agent built for them.
 *
 * Past, present and future live in a single state object updated by one functional
 * setState. The obvious shape — three `useState` calls, with `commit` calling `setPast`
 * from inside `setPresent`'s updater — is subtly broken: React may run an updater more
 * than once (it does under StrictMode), and a nested setState in there pushes the same
 * history entry twice.
 *
 * Dragging is the reason `commit` takes a `coalesce` key: a drag fires a change event per
 * frame, and pushing each one would make undo step the node back across the screen a pixel
 * at a time. Consecutive commits sharing a key replace one another instead of stacking.
 */
import { useCallback, useState } from 'react';

const LIMIT = 100;

type Timeline<T> = {
  past: T[];
  present: T;
  future: T[];
  /** The coalesce key of the last commit, so the next one knows whether to merge. */
  lastKey: string | null;
};

export type History<T> = {
  present: T;
  canUndo: boolean;
  canRedo: boolean;
  /** Push a new state. `coalesce` merges consecutive commits sharing the same key. */
  commit: (next: T, coalesce?: string) => void;
  undo: () => void;
  redo: () => void;
  /** Replace everything without recording a step — for loading a fresh value from the server. */
  reset: (value: T) => void;
};

export function useHistory<T>(initial: T): History<T> {
  const [timeline, setTimeline] = useState<Timeline<T>>({
    past: [],
    present: initial,
    future: [],
    lastKey: null,
  });

  const commit = useCallback((next: T, coalesce?: string) => {
    setTimeline((current) => {
      // Same continuous gesture: swap the present, leave the history alone.
      if (coalesce && coalesce === current.lastKey) {
        return { ...current, present: next, future: [] };
      }
      return {
        past: [...current.past, current.present].slice(-LIMIT),
        present: next,
        future: [],
        lastKey: coalesce ?? null,
      };
    });
  }, []);

  const undo = useCallback(() => {
    setTimeline((current) => {
      if (current.past.length === 0) return current;
      return {
        past: current.past.slice(0, -1),
        present: current.past[current.past.length - 1],
        future: [current.present, ...current.future],
        lastKey: null,
      };
    });
  }, []);

  const redo = useCallback(() => {
    setTimeline((current) => {
      if (current.future.length === 0) return current;
      const [next, ...rest] = current.future;
      return {
        past: [...current.past, current.present],
        present: next,
        future: rest,
        lastKey: null,
      };
    });
  }, []);

  const reset = useCallback((value: T) => {
    setTimeline({ past: [], present: value, future: [], lastKey: null });
  }, []);

  return {
    present: timeline.present,
    canUndo: timeline.past.length > 0,
    canRedo: timeline.future.length > 0,
    commit,
    undo,
    redo,
    reset,
  };
}
