import { describe, expect, it } from 'vitest';
import {
  computeLayout,
  fitReadouts,
  GUTTER,
  HEAD_HEIGHT,
  type ReadBlock,
  type Rect,
} from './consoleLayout';

/** Viewports, and the same with the bottom strip taken off. */
const SIZES = [
  [1024, 600],
  [1366, 768],
  [1920, 1000],
  [2560, 1080],
  [3440, 1440],
].flatMap(([w, h]) => [
  [w, h],
  [w, (h as number) - 48],
]) as [number, number][];

const overlap = (a: Rect, b: Rect) =>
  a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

describe.each(SIZES)('console layout at %i×%i', (width, height) => {
  const layout = computeLayout(width, height);
  const { comb, triad, list, left, right, alert, margin, readLeft, readRight } = layout;

  it('keeps a gutter between any two honeycomb cells, all inside the viewport', () => {
    expect(comb.slots.length).toBeGreaterThanOrEqual(8);
    comb.slots.forEach((a, i) => {
      expect(a.x - comb.cell / 2).toBeGreaterThanOrEqual(comb.x - 0.01);
      expect(a.x + comb.cell / 2).toBeLessThanOrEqual(width - margin + 0.01);
      expect(a.y + comb.cellHeight / 2).toBeLessThanOrEqual(height - margin);
      for (const b of comb.slots.slice(i + 1)) {
        // Hexagons of one orientation: centres this far apart leave the whole gutter.
        expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThanOrEqual(comb.cell + GUTTER - 0.01);
      }
    });
    expect(GUTTER).toBeGreaterThanOrEqual(6);
  });

  it('keeps every block inside the viewport and apart from the others', () => {
    const blocks: Rect[] = [list, left, right, alert, comb, layout.hazardTop, layout.hazardBottom];
    for (const block of [...blocks, triad, readLeft, readRight]) {
      if (!block) continue;
      expect(block.x).toBeGreaterThanOrEqual(0);
      expect(block.y).toBeGreaterThanOrEqual(0);
      expect(block.x + block.width).toBeLessThanOrEqual(width);
      expect(block.y + block.height).toBeLessThanOrEqual(height + 0.01);
    }
    const all = [...blocks, readLeft, readRight].filter((b): b is Rect => b !== null);
    all.forEach((a, i) => {
      for (const b of all.slice(i + 1)) expect(overlap(a, b)).toBe(false);
    });
  });

  it('anchors the side columns to the edges', () => {
    expect(list.x).toBeLessThanOrEqual(48);
    expect(width - (comb.x + comb.width)).toBeLessThanOrEqual(28);
  });

  it('centres the triad in its band, clear of the blocks around it', () => {
    const k = triad.scale;
    expect(triad.cx).toBe(width / 2);
    expect(triad.y).toBeGreaterThanOrEqual(margin - 0.01);
    expect(triad.y + triad.height).toBeLessThanOrEqual(height - margin + 0.01);
    // The title blocks flank Balthasar and end above the two lower hexagons.
    expect(left.x + left.width).toBeLessThan(triad.cx - 92 * k);
    expect(right.x).toBeGreaterThan(triad.cx + 92 * k);
    expect(left.width).toBeGreaterThanOrEqual(150);
    expect(right.width).toBeGreaterThanOrEqual(150);
    expect(left.y + HEAD_HEIGHT * layout.ts).toBeLessThanOrEqual(triad.y + 264 * k);
    expect(list.x + list.width).toBeLessThan(triad.x);
    expect(comb.x).toBeGreaterThan(triad.x + triad.width);
    // The alert sits under Casper, before the joining line.
    expect(alert.x + alert.width).toBeLessThan(triad.cx - 102 * k);
    expect(alert.y).toBeGreaterThan(triad.y + 476 * k);
  });
});

describe('console layout growth', () => {
  it('gives more honeycomb cells and read-out room to a larger screen', () => {
    const small = computeLayout(1024, 552);
    const large = computeLayout(3440, 1392);
    expect(small.readLeft).toBeNull();
    expect(large.readLeft).not.toBeNull();
    expect(large.readRight).not.toBeNull();
    expect(large.comb.columns).toBeGreaterThan(small.comb.columns);
  });

  it('never cuts a row: whole blocks only, lists as long as they fit', () => {
    const rows = [1, 2, 3, 4, 5].map((n) => ({ id: `${n}`, label: 'Voce', value: `${n}` }));
    const blocks: ReadBlock[] = [
      { id: 'a', title: 'A', rows },
      { id: 'b', title: 'B', rows },
      { id: 'c', title: 'C', rows, list: true },
    ];
    const area = { x: 0, y: 0, width: 200, height: 190 };
    const placed = fitReadouts(area, blocks, 1);
    expect(placed.map((b) => [b.id, b.rows.length])).toEqual([
      ['a', 5],
      ['c', 1],
    ]);
    for (const block of placed) {
      expect(block.y + block.height).toBeLessThanOrEqual(area.height);
    }
  });
});
