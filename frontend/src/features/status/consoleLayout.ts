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
  list: Rect;
  left: Rect;
  right: Rect;
  alert: Rect;
  comb: Comb;
  hazardTop: Rect;
  hazardBottom: Rect;
  /** Free space under the title blocks, or null when too narrow to hold a read-out. */
  readLeft: Rect | null;
  readRight: Rect | null;
}

const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));

const READ_MIN = 150;
const READ_WIDEST = 300;
const BOX_MIN = 150;
const BOX_WIDEST = 260;

export function computeLayout(width: number, height: number): ConsoleLayout {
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
  list.height = alert.y - GAP - list.y;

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
  const rows = Math.max(1, Math.floor((combH - cellHeight) / rowPitch) + 1);
  const slots: Comb['slots'] = [];
  for (let row = 0; row < rows; row += 1) {
    for (let col = 0; col < columns; col += 1) {
      slots.push({
        x: combX + cell / 2 + col * pitch + (row % 2) * (pitch / 2),
        y: combY + cellHeight / 2 + row * rowPitch,
      });
    }
  }

  /** A title block centred in its band. */
  const head = (from: number, to: number): Rect => {
    const w = Math.min(to - from, BOX_WIDEST * ts);
    return { x: (from + to - w) / 2, y: headTop, width: w, height: HEAD_HEIGHT * ts };
  };
  const left = head(list.x + list.width + GAP, atX(408) - GAP);
  const right = head(atX(592) + GAP, combX - GAP);

  const read = (from: number, to: number, top: number, bottom: number): Rect | null => {
    if (to - from < READ_MIN) return null;
    const w = Math.min(to - from, READ_WIDEST * ts);
    return { x: (from + to - w) / 2, y: top, width: w, height: Math.max(0, bottom - top) };
  };
  const readTop = headTop + HEAD_HEIGHT * ts + GAP;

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
    left,
    right,
    alert,
    comb: { x: combX, y: combY, width: combW, height: combH, cell, cellHeight, columns, slots },
    hazardTop: { x: combX, y: margin, width: combW, height: hazard },
    hazardBottom: { x: combX, y: height - margin - hazard, width: combW, height: hazard },
    readLeft: read(list.x + list.width + GAP, atX(306) - GAP, readTop, alert.y - GAP),
    readRight: read(atX(694) + GAP, combX - GAP, readTop, height - margin - hazard - GAP),
  };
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
