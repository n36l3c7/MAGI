/**
 * Geometry of the console drawing, computed from the measured size of its container: pure
 * functions of width and height, in CSS pixels. The drawing is one SVG whose viewBox is
 * that size, so nothing is letterboxed.
 */

/** Below this width the drawing gives way to a vertical list. */
export const STACK_BELOW = 1024;
/** Gap between blocks, the same rhythm as `--space-4`. */
export const GAP = 16;
/** Gutter between two cells of the honeycomb. */
export const GUTTER = 8;

/** The triad in its own units: the hexagons, the tab above and the plate below. */
export const TRIAD_BOX = { x: 306, y: 26, width: 388, height: 530, centre: 500 } as const;

/** Height of a title block (heading, box, lines under it), in units of `ts`. */
export const HEAD_HEIGHT = 214;

const SQRT3 = Math.sqrt(3);
const ADVANCE = 0.62;

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface Comb extends Rect {
  /** Width and height of one pointy-top cell. */
  cell: number;
  cellHeight: number;
  columns: number;
  /** Cell centres, row by row, left to right. */
  slots: { x: number; y: number }[];
}

export interface ConsoleLayout {
  width: number;
  height: number;
  margin: number;
  /** Scale of the texts and boxes outside the triad. */
  ts: number;
  triad: Rect & { scale: number; cx: number };
  /** The column of the checks: only as tall as the rows it holds. */
  list: Rect;
  /** One row per check that fits, top to bottom. */
  checks: Rect[];
  left: Rect;
  right: Rect;
  alert: Rect;
  comb: Comb;
  hazardTop: Rect;
  hazardBottom: Rect;
  /** The free columns the read-outs are flowed into, the first to be filled first. */
  wells: Well[];
}

export interface Well extends Rect {
  id: string;
  side: 'left' | 'right';
}

/** How much there is to draw: the number of checks and of honeycomb cells wanted. */
export interface ConsoleContent {
  checks?: number;
  cells?: number;
}

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

const READ_MIN = 150;
/** Preferred and widest read-out column, in units of `ts`. */
const READ_COLUMN = 220;
const READ_WIDEST = 360;
/** Height of one check row, in units of `ts`. */
const CHECK_ROW = 32;
const BOX_MIN = 150;
const BOX_WIDEST = 260;

/** Splits a free band into as many read-out columns as it holds, centred in it. */
function columnsIn(
  id: string,
  side: Well['side'],
  from: number,
  to: number,
  top: number,
  bottom: number,
  ts: number,
): Well[] {
  const band = to - from;
  if (band < READ_MIN || bottom <= top) return [];
  const count = Math.max(1, Math.floor((band + GAP) / (READ_COLUMN * ts + GAP)));
  const column = Math.min(READ_WIDEST * ts, (band - (count - 1) * GAP) / count);
  const start = from + (band - count * column - (count - 1) * GAP) / 2;
  return Array.from({ length: count }, (_, i) => ({
    id: `${id}-${i}`,
    side,
    x: start + i * (column + GAP),
    y: top,
    width: column,
    height: bottom - top,
  }));
}

export function computeLayout(
  width: number,
  height: number,
  { checks: checkCount = 8, cells = 8 }: ConsoleContent = {},
): ConsoleLayout {
  const unit = Math.min(width / 1000, height / 600);
  const margin = Math.round(clamp(12 * unit, 12, 28));
  const base = clamp(unit, 1, 1.8);
  const cx = width / 2;

  const cellFor = (ts: number) => Math.round(clamp(64 * ts, 66, 110));
  const combWidth = (cell: number, columns: number) =>
    columns * (cell + GUTTER) - GUTTER + (cell + GUTTER) / 2;

  // The triad takes the height, but leaves a band for a title block on each side.
  const scale = clamp(
    Math.min(
      (height - 2 * margin) / TRIAD_BOX.height,
      (width * 0.42) / TRIAD_BOX.width,
      (cx - margin - combWidth(cellFor(base), 2) - 2 * GAP - BOX_MIN) / 92,
    ),
    0.8,
    2.4,
  );
  const triadTop = Math.max(margin, (height - TRIAD_BOX.height * scale) / 2);
  const atY = (y: number) => triadTop + (y - TRIAD_BOX.y) * scale;
  const atX = (x: number) => cx + (x - TRIAD_BOX.centre) * scale;
  const casperTop = atY(290);

  const headTop = Math.max(margin, triadTop);
  const ts = clamp(Math.min(base, (casperTop - headTop - GAP) / HEAD_HEIGHT), 0.85, 1.8);

  const list: Rect = {
    x: margin + GAP,
    y: margin,
    width: Math.round(170 * ts),
    height: 0,
  };
  const alertHeight = clamp(Math.min(46 * ts, 54 * scale - 8), 36, 80);
  const alert: Rect = {
    x: list.x,
    y: height - margin - alertHeight,
    // Ends before the line that joins Casper to the plate.
    width: atX(398) - GAP - list.x,
    height: alertHeight,
  };
  const listRoom = alert.y - GAP - list.y;
  const step = CHECK_ROW * ts;
  const checks: Rect[] = Array.from(
    { length: Math.min(checkCount, Math.max(1, Math.floor(listRoom / step))) },
    (_, i) => ({ x: list.x, y: list.y + i * step, width: list.width, height: step }),
  );
  list.height = checks.length * step;

  // Honeycomb: anchored right, as wide as it can be while the read-outs keep their room.
  const cell = cellFor(ts);
  const cellHeight = (cell * 2) / SQRT3;
  const spare = width - margin - (atX(694) + GAP + 200 * ts + GAP);
  const budget = Math.min(width * 0.22, spare);
  let columns = 2;
  while (columns < 6 && combWidth(cell, columns + 1) <= budget) columns += 1;
  const combW = combWidth(cell, columns);
  const hazard = 26 * ts;
  const combX = width - margin - combW;
  const combY = margin + hazard + GAP + 20 * ts;
  const combH = height - margin - hazard - GAP - combY;
  const pitch = cell + GUTTER;
  const rowPitch = (pitch * SQRT3) / 2;
  // Only the cells there is something for: no empty comb, and what is left below is free.
  const rowsThatFit = Math.max(1, Math.floor((combH - cellHeight) / rowPitch) + 1);
  const shown = Math.min(cells, rowsThatFit * columns);
  const slots: Comb['slots'] = Array.from({ length: shown }, (_, i) => {
    const row = Math.floor(i / columns);
    return {
      x: combX + cell / 2 + (i % columns) * pitch + (row % 2) * (pitch / 2),
      y: combY + cellHeight / 2 + row * rowPitch,
    };
  });
  const combUsed = shown > 0 ? cellHeight + (Math.ceil(shown / columns) - 1) * rowPitch : 0;

  /** A title block centred in its band. */
  const head = (from: number, to: number): Rect => {
    const w = Math.min(to - from, BOX_WIDEST * ts);
    return { x: (from + to - w) / 2, y: headTop, width: w, height: HEAD_HEIGHT * ts };
  };
  const left = head(list.x + list.width + GAP, atX(408) - GAP);
  const right = head(atX(592) + GAP, combX - GAP);

  const readTop = headTop + HEAD_HEIGHT * ts + GAP;
  const leftBottom = alert.y - GAP;
  const rightBottom = height - margin - hazard - GAP;
  const underList = list.y + list.height + GAP;
  const underComb = shown > 0 ? combY + combUsed + GAP : combY - 20 * ts;
  const column = (
    id: string,
    side: Well['side'],
    x: number,
    w: number,
    top: number,
    bottom: number,
  ): Well[] => (bottom > top ? [{ id, side, x, y: top, width: w, height: bottom - top }] : []);
  const wells: Well[] = [
    // The space beside the checks and the comb first: that is where black bands would show.
    ...column('under-list', 'left', list.x, list.width, underList, leftBottom),
    ...columnsIn(
      'left',
      'left',
      list.x + list.width + GAP,
      atX(306) - GAP,
      readTop,
      leftBottom,
      ts,
    ),
    ...column('under-comb', 'right', combX, combW, underComb, rightBottom),
    ...columnsIn('right', 'right', atX(694) + GAP, combX - GAP, readTop, rightBottom, ts),
  ];

  return {
    width,
    height,
    margin,
    ts,
    triad: {
      x: atX(TRIAD_BOX.x),
      y: triadTop,
      width: TRIAD_BOX.width * scale,
      height: TRIAD_BOX.height * scale,
      scale,
      cx,
    },
    list,
    checks,
    left,
    right,
    alert,
    comb: {
      x: combX,
      y: combY,
      width: combW,
      height: combUsed,
      cell,
      cellHeight,
      columns,
      slots,
    },
    hazardTop: { x: combX, y: margin, width: combW, height: hazard },
    hazardBottom: { x: combX, y: height - margin - hazard, width: combW, height: hazard },
    wells,
  };
}

/**
 * The items that fit in `room`: the highest priorities, shown in their original order.
 * At equal priority the earlier one stays.
 */
export function keepByPriority<T extends { priority: number }>(
  items: readonly T[],
  room: number,
): T[] {
  const kept = new Set(
    [...items].sort((a, b) => b.priority - a.priority).slice(0, Math.max(0, room)),
  );
  return items.filter((item) => kept.has(item));
}

export interface ReadRow {
  id: string;
  label: string;
  value: string;
  /** Compact forms, used in the drawing when the full row does not fit on one line. */
  short?: { label?: string; value?: string };
  /** Left out first when the block does not fit. */
  optional?: boolean;
}

export interface ReadBlock {
  id: string;
  title: string;
  rows: ReadRow[];
  /** Label over value, and rows may be left out from the end (a list of events). */
  list?: boolean;
  /** Higher is placed first; what finds no room is the lowest. */
  priority?: number;
  /** The side whose columns are tried first. */
  side?: 'left' | 'right';
}

export interface PlacedRow extends ReadRow {
  y: number;
  stacked: boolean;
}

export interface PlacedBlock {
  id: string;
  title: string;
  y: number;
  height: number;
  rows: PlacedRow[];
}

/** Cut a text to what `width` holds at `size` pixels of the monospace face. */
export function cut(text: string, width: number, size: number): string {
  const max = Math.max(1, Math.floor(width / (size * ADVANCE)));
  return text.length <= max ? text : `${text.slice(0, max - 1)}…`;
}

/** The smallest space between a label and its value on one line. */
const ROW_SPACE = 8;

/**
 * Stacks the read-out blocks in `area`, in order. A row of a block that is not a list stays
 * on one line, in its compact form if need be; a block that cannot do that, or does not fit,
 * is left out whole (after giving up its optional rows). A list puts the label over the value
 * and keeps the rows that fit. No row is ever drawn cut in half.
 */
export function fitReadouts(area: Rect, blocks: readonly ReadBlock[], ts: number): PlacedBlock[] {
  const size = 11 * ts;
  const line = 16 * ts;
  const head = 24 * ts;
  const bottom = area.y + area.height;
  const fits = (label: string, value: string) =>
    (label.length + value.length) * size * ADVANCE + ROW_SPACE <= area.width;
  const oneLine = (row: ReadRow): ReadRow | null => {
    const value = row.short?.value ?? row.value;
    const label = row.short?.label ?? row.label;
    // The full row first, then the compact value, then both compact.
    const forms: [string, string][] = [
      [row.label, row.value],
      [row.label, value],
      [label, value],
    ];
    const found = forms.find((form) => fits(...form));
    return found ? { ...row, label: found[0], value: found[1] } : null;
  };
  const placed: PlacedBlock[] = [];
  let top = area.y;
  for (const block of blocks) {
    let rows: PlacedRow[] = [];
    let y = top + head;
    if (block.list) {
      for (const row of block.rows) {
        const next = y + line * 2 + 4 * ts;
        if (next > bottom) break;
        rows.push({ ...row, y, stacked: true });
        y = next;
      }
    } else {
      let wanted = block.rows.map(oneLine);
      if (wanted.includes(null) || y + line * wanted.length > bottom) {
        wanted = block.rows.filter((row) => !row.optional).map(oneLine);
      }
      if (wanted.includes(null) || y + line * wanted.length > bottom) continue;
      rows = (wanted as ReadRow[]).map((row) => {
        const at = y;
        y += line;
        return { ...row, y: at, stacked: false };
      });
    }
    if (rows.length === 0) continue;
    placed.push({ id: block.id, title: block.title, y: top, height: y - top, rows });
    top = y + GAP;
  }
  return placed;
}

export interface FlowedBlock {
  area: Well;
  block: PlacedBlock;
}

/**
 * Flows the blocks into the wells by priority: each takes the first column of its side (then
 * of the other) that holds it whole. A list goes on in the next column with the rows left.
 * What finds no room is dropped; nothing is shrunk.
 */
export function flowReadouts(
  wells: readonly Well[],
  blocks: readonly ReadBlock[],
  ts: number,
): FlowedBlock[] {
  const tops = new Map(wells.map((well) => [well.id, well.y]));
  const out: FlowedBlock[] = [];
  for (const block of [...blocks].sort((a, b) => (b.priority ?? 0) - (a.priority ?? 0))) {
    const side = block.side ?? 'left';
    const order = [
      ...wells.filter((w) => w.side === side),
      ...wells.filter((w) => w.side !== side),
    ];
    let rows = block.rows;
    for (const well of order) {
      const top = tops.get(well.id)!;
      const [placed] = fitReadouts(
        { ...well, y: top, height: well.y + well.height - top },
        [{ ...block, rows }],
        ts,
      );
      if (!placed) continue;
      tops.set(well.id, top + placed.height + GAP);
      out.push({ area: well, block: placed });
      if (!block.list) break;
      rows = rows.slice(placed.rows.length);
      if (rows.length === 0) break;
    }
  }
  return out;
}
