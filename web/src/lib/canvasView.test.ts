import { describe, expect, it } from 'vitest';
import { CARD_HEIGHT, CARD_WIDTH, cardOffScreen, positionOf } from './canvasView';

const pane = { width: 1000, height: 600 };
const identity: [number, number, number] = [0, 0, 1];

describe('positionOf', () => {
  it('uses the position the server laid out', () => {
    expect(positionOf({ position: { x: 400, y: 256 } }, 3)).toEqual({ x: 400, y: 256 });
  });

  // A blueprint written before the server laid graphs out has no positions, and the
  // fallback has to be the same one the cards are drawn at, or the fit frames empty space.
  it('falls back to the same pitch the cards are drawn at', () => {
    expect(positionOf({}, 0)).toEqual({ x: 80, y: 80 });
    expect(positionOf({}, 2)).toEqual({ x: 80, y: 432 });
  });
});

describe('cardOffScreen', () => {
  it('is false for a card sitting inside the pane', () => {
    expect(cardOffScreen({ x: 100, y: 100 }, identity, pane)).toBe(false);
  });

  it('is true for a card the view has been panned away from', () => {
    // The run is at (80, 1664) -- step ten of a column -- and the view is at the top.
    expect(cardOffScreen({ x: 80, y: 1664 }, identity, pane)).toBe(true);
  });

  it('is true for a card off the top, which a pan downwards leaves behind', () => {
    expect(cardOffScreen({ x: 80, y: 80 }, [0, -400, 1], pane)).toBe(true);
  });

  it('counts a card only partly in frame as off screen', () => {
    // Bottom edge exactly on the pane's edge: still not fully readable.
    const y = (pane.height - CARD_HEIGHT) / 1;
    expect(cardOffScreen({ x: 100, y }, identity, pane)).toBe(true);
  });

  it('reads the zoom, so zooming out does not strand the run', () => {
    const far = { x: 2000, y: 100 };
    expect(cardOffScreen(far, identity, pane)).toBe(true);
    // Zoomed out far enough, the same card is comfortably in frame.
    expect(cardOffScreen(far, [0, 0, 0.4], pane)).toBe(false);
  });

  it('has nothing to rescue before React Flow has measured the pane', () => {
    expect(cardOffScreen({ x: 9999, y: 9999 }, identity, { width: 0, height: 0 })).toBe(false);
  });

  it('keeps the whole card in frame, not just its corner', () => {
    const justInside = { x: pane.width - CARD_WIDTH - 20, y: 20 };
    expect(cardOffScreen(justInside, identity, pane)).toBe(false);
    expect(cardOffScreen({ x: justInside.x + 10, y: 20 }, identity, pane)).toBe(true);
  });
});
