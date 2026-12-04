/**
 * Where a step sits on the canvas, and whether you can see it.
 *
 * Pure geometry, kept out of the component so it can be reasoned about and tested without
 * a viewport. Drawing, fitting and following all read positions from here: a fit that
 * frames the origin while the cards render at (80, 80) is a canvas that is working
 * perfectly and showing you nothing.
 */

/** The card's box, fixed so the layout and the viewport can be worked out without a DOM. */
export const CARD_WIDTH = 272;
export const CARD_HEIGHT = 112;

export type Point = { x: number; y: number };

/**
 * The server lays out by graph depth, but an older blueprint has no positions at all, and
 * then this fallback is the only answer there is. It matches the server's pitch
 * (`_layout` in `core/agents/architect.py`).
 */
export function positionOf(node: { position?: Point }, index: number): Point {
  return node.position ?? { x: 80, y: 80 + index * 176 };
}

/**
 * Is the card at `position` outside the pane, given React Flow's transform?
 *
 * This is what makes following a standing invariant rather than a one-shot on each change
 * of step. Anything that moves the view -- a pan, a zoom, a window resize, the run log
 * opening underneath -- is answered the same way, so "following" cannot stay lit over an
 * empty canvas until the run happens to reach the next step.
 *
 * A pane that has not been measured yet reports nothing to rescue; the caller waits for
 * React Flow to measure itself before it moves the viewport at all.
 */
export function cardOffScreen(
  position: Point,
  transform: [number, number, number],
  size: { width: number; height: number },
  margin = 16,
): boolean {
  if (!size.width || !size.height) return false;
  const [x, y, zoom] = transform;
  const left = position.x * zoom + x;
  const top = position.y * zoom + y;
  return (
    left < margin ||
    top < margin ||
    left + CARD_WIDTH * zoom > size.width - margin ||
    top + CARD_HEIGHT * zoom > size.height - margin
  );
}
