import { describe, expect, it } from 'vitest';
import {
  computeLayout,
  fitReadouts,
  flowReadouts,
  keepByPriority,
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
  [1920, 1080],
  [2560, 1080],
  [3440, 1440],
].flatMap(([w, h]) => [
  [w, h],
  [w, (h as number) - 48],
]) as [number, number][];

const overlap = (a: Rect, b: Rect) =>
  a.x + 0.01 < b.x + b.width &&
  b.x + 0.01 < a.x + a.width &&
  a.y + 0.01 < b.y + b.height &&
  b.y + 0.01 < a.y + a.height;

describe.each(SIZES)('console layout at %i×%i', (width, height) => {
  const layout = computeLayout(width, height);
  const { comb, triad, list, left, right, alert, margin, wells } = layout;

  it('keeps a gutter between any two honeycomb cells, all inside the viewport', () => {
    // As many cells as asked for: none is left empty.
    expect(comb.slots).toHaveLength(8);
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
    for (const content of [undefined, { checks: 60, cells: 60 }, { checks: 0, cells: 0 }]) {
      const full = computeLayout(width, height, content);
      const blocks: Rect[] = [
        full.list,
        full.left,
        full.right,
        full.alert,
        full.comb,
        full.hazardTop,
        full.hazardBottom,
        ...full.wells,
      ];
      for (const block of [...blocks, full.triad, ...full.checks]) {
        expect(block.x).toBeGreaterThanOrEqual(0);
        expect(block.y).toBeGreaterThanOrEqual(0);
        expect(block.x + block.width).toBeLessThanOrEqual(width);
        expect(block.y + block.height).toBeLessThanOrEqual(height + 0.01);
      }
      const apart = (list: Rect[]) =>
        list.forEach((a, i) => {
          for (const b of list.slice(i + 1)) expect(overlap(a, b)).toBe(false);
        });
      // A comb with no cells has no height and covers nothing.
      apart(blocks.filter((b) => b.height > 0));
      apart([...full.checks]);
      for (const well of full.wells) expect(overlap(well, full.triad)).toBe(false);
    }
  });

  it('places read-outs by priority, without overlap and inside their columns', () => {
    const rows = Array.from({ length: 6 }, (_, i) => ({ id: `${i}`, label: 'Voce', value: '1' }));
    const blocks: ReadBlock[] = Array.from({ length: 40 }, (_, i) => ({
      id: `b${i}`,
      title: 'Blocco',
      rows,
      priority: i,
      side: i % 2 ? 'right' : 'left',
    }));
    const placed = flowReadouts(wells, blocks, layout.ts);
    const kept = placed.map((p) => Number(p.block.id.slice(1)));
    // Equal blocks: what stays is exactly the highest priorities.
    expect([...kept].sort((a, b) => b - a)).toEqual(
      Array.from({ length: kept.length }, (_, i) => 39 - i),
    );
    const boxes = placed.map(({ area, block }) => ({
      x: area.x,
      y: block.y,
      width: area.width,
      height: block.height,
    }));
    boxes.forEach((a, i) => {
      expect(a.y + a.height).toBeLessThanOrEqual(height);
      expect(overlap(a, triad)).toBe(false);
      for (const b of boxes.slice(i + 1)) expect(overlap(a, b)).toBe(false);
    });
  });

  it('keeps the highest priorities when the checks do not all fit', () => {
    const items = Array.from({ length: 80 }, (_, i) => ({ id: i, priority: (i * 37) % 80 }));
    const slots = computeLayout(width, height, { checks: items.length }).checks.length;
    const kept = keepByPriority(items, slots - 1);
    expect(kept).toHaveLength(slots - 1);
    const dropped = items.filter((item) => !kept.includes(item));
    expect(Math.min(...kept.map((k) => k.priority))).toBeGreaterThan(
      Math.max(...dropped.map((d) => d.priority)),
    );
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
  it('gives more honeycomb columns and read-out room to a larger screen', () => {
    const area = (w: number, h: number) =>
      computeLayout(w, h).wells.reduce((sum, well) => sum + well.width * well.height, 0);
    expect(area(3440, 1392)).toBeGreaterThan(area(1024, 552) * 4);
    expect(computeLayout(3440, 1392).comb.columns).toBeGreaterThan(
      computeLayout(1024, 552).comb.columns,
    );
    // Ultrawide: the space between the edges and the triad is split in more columns.
    expect(computeLayout(3440, 1392).wells.length).toBeGreaterThan(3);
  });

  it('goes on with a list in the next column', () => {
    const rows = Array.from({ length: 9 }, (_, i) => ({ id: `${i}`, label: 'Voce', value: '1' }));
    const well = { x: 0, y: 0, width: 200, height: 140, side: 'left' as const };
    const placed = flowReadouts(
      [
        { ...well, id: 'a' },
        { ...well, id: 'b', x: 220 },
      ],
      [{ id: 'l', title: 'L', rows, list: true }],
      1,
    );
    expect(placed.map((p) => p.block.rows.map((r) => r.id))).toEqual([
      ['0', '1', '2'],
      ['3', '4', '5'],
    ]);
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
