/** A spreadsheet reads a cell that starts like this as a formula; a number is left alone. */
const FORMULA = /^\s*[=+\-@]/;
const NUMBER = /^[+-]?\d+(\.\d+)?([eE][+-]?\d+)?$/;

function field(value: string): string {
  // The cells come from another system: none may run when the file is opened.
  // Pasted into a spreadsheet, a line break or a tab starts another row or cell.
  const flat = value.replace(/[\t\r\n]+/g, ' ');
  const safe = FORMULA.test(flat) && !NUMBER.test(flat) ? `'${flat}` : flat;
  return `"${safe.replaceAll('"', '""')}"`;
}

/** RFC 4180: every field quoted, lines ended by CR LF. */
export const toCsv = (columns: readonly string[], rows: readonly (readonly string[])[]): string =>
  [columns, ...rows].map((line) => line.map(field).join(',')).join('\r\n');
