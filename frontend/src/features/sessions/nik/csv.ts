/** A spreadsheet reads a cell that starts like this as a formula; a number is left alone. */
const FORMULA = /^[=+\-@\t\r]/;
const NUMBER = /^[+-]?\d+(\.\d+)?([eE][+-]?\d+)?$/;

function field(value: string): string {
  // The cells come from another system: none may run when the file is opened.
  const safe = FORMULA.test(value) && !NUMBER.test(value) ? `'${value}` : value;
  return `"${safe.replaceAll('"', '""')}"`;
}

/** RFC 4180: every field quoted, lines ended by CR LF. */
export const toCsv = (columns: readonly string[], rows: readonly (readonly string[])[]): string =>
  [columns, ...rows].map((line) => line.map(field).join(',')).join('\r\n');
