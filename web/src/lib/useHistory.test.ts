/**
 * Undo/redo.
 *
 * Worth testing rather than eyeballing, because the two things that make this hook useful
 * are both easy to get subtly wrong and hard to notice by hand:
 *
 *  - coalescing. A drag commits a position per frame. Without merging, one ⌘Z steps the
 *    node back a single pixel and the user presses it forty times.
 *  - a single atomic state update. The obvious three-`useState` version calls `setPast`
 *    from inside `setPresent`'s updater, and React may run an updater more than once —
 *    under StrictMode it always does — which silently double-pushes history entries.
 *    `commitsOnceUnderStrictMode` below is the regression guard for that.
 */
import { act, renderHook } from '@testing-library/react';
import { StrictMode } from 'react';
import { describe, expect, it } from 'vitest';
import { useHistory } from '@/lib/useHistory';

describe('useHistory', () => {
  it('starts with the initial value and nothing to undo', () => {
    const { result } = renderHook(() => useHistory('a'));
    expect(result.current.present).toBe('a');
    expect(result.current.canUndo).toBe(false);
    expect(result.current.canRedo).toBe(false);
  });

  it('walks backwards and forwards through commits', () => {
    const { result } = renderHook(() => useHistory('a'));

    act(() => result.current.commit('b'));
    act(() => result.current.commit('c'));
    expect(result.current.present).toBe('c');

    act(() => result.current.undo());
    expect(result.current.present).toBe('b');
    act(() => result.current.undo());
    expect(result.current.present).toBe('a');
    expect(result.current.canUndo).toBe(false);

    act(() => result.current.redo());
    expect(result.current.present).toBe('b');
    expect(result.current.canRedo).toBe(true);
  });

  it('drops the redo stack once a new branch is committed', () => {
    const { result } = renderHook(() => useHistory('a'));
    act(() => result.current.commit('b'));
    act(() => result.current.undo());
    act(() => result.current.commit('c'));

    expect(result.current.canRedo).toBe(false);
    act(() => result.current.undo());
    expect(result.current.present).toBe('a');
  });

  it('does nothing at either end of the timeline', () => {
    const { result } = renderHook(() => useHistory('a'));
    act(() => result.current.undo());
    act(() => result.current.redo());
    expect(result.current.present).toBe('a');
  });

  it('collapses a run of commits sharing a coalesce key', () => {
    const { result } = renderHook(() => useHistory('start'));

    // One drag: many commits, one undo step back to where it began.
    act(() => result.current.commit('x1', 'move:a'));
    act(() => result.current.commit('x2', 'move:a'));
    act(() => result.current.commit('x3', 'move:a'));
    expect(result.current.present).toBe('x3');

    act(() => result.current.undo());
    expect(result.current.present).toBe('start');
  });

  it('starts a new step when the coalesce key changes', () => {
    const { result } = renderHook(() => useHistory('start'));
    act(() => result.current.commit('a1', 'move:a'));
    act(() => result.current.commit('b1', 'move:b'));

    act(() => result.current.undo());
    expect(result.current.present).toBe('a1');
    act(() => result.current.undo());
    expect(result.current.present).toBe('start');
  });

  it('does not merge an uncoalesced commit into the drag before it', () => {
    const { result } = renderHook(() => useHistory('start'));
    act(() => result.current.commit('dragged', 'move:a'));
    act(() => result.current.commit('deleted'));

    act(() => result.current.undo());
    expect(result.current.present).toBe('dragged');
  });

  it('does not resume coalescing across an undo', () => {
    // Undo clears the key, so the next commit is its own step rather than silently
    // overwriting the state the user just came back to.
    const { result } = renderHook(() => useHistory('start'));
    act(() => result.current.commit('a1', 'move:a'));
    act(() => result.current.undo());
    act(() => result.current.commit('a2', 'move:a'));

    act(() => result.current.undo());
    expect(result.current.present).toBe('start');
  });

  it('reset clears the timeline without recording a step', () => {
    const { result } = renderHook(() => useHistory('a'));
    act(() => result.current.commit('b'));
    act(() => result.current.reset('server'));

    expect(result.current.present).toBe('server');
    expect(result.current.canUndo).toBe(false);
    expect(result.current.canRedo).toBe(false);
  });

  it('commits once under StrictMode, whose double-invoked updaters break naive versions', () => {
    const { result } = renderHook(() => useHistory('a'), { wrapper: StrictMode });

    act(() => result.current.commit('b'));
    act(() => result.current.undo());

    // A double-pushed history would need two undos to get back, leaving 'a' unreached.
    expect(result.current.present).toBe('a');
    expect(result.current.canUndo).toBe(false);
  });

  it('keeps history bounded so a long session cannot grow without limit', () => {
    const { result } = renderHook(() => useHistory(0));
    for (let step = 1; step <= 150; step += 1) {
      act(() => result.current.commit(step));
    }
    expect(result.current.present).toBe(150);

    // The cap is 100 entries; undoing past it stops rather than reaching 0.
    for (let step = 0; step < 150; step += 1) {
      act(() => result.current.undo());
    }
    expect(result.current.canUndo).toBe(false);
    expect(result.current.present).toBeGreaterThan(0);
  });
});
