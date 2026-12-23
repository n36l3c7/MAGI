import type { ExportedFile } from '../../api/exports';

/** A title as a file name: no path separators or characters Windows refuses. */
export function safeFileName(title: string): string {
  // eslint-disable-next-line no-control-regex
  const cleaned = title.replace(/[\\/:*?"<>|\u0000-\u001f]+/g, '-').trim();
  return cleaned || 'export';
}

/** Saves an export through a temporary link; the name is the server's, else `<title>.<ext>`. */
export function saveExport(file: ExportedFile, fallbackTitle: string, extension = 'md'): string {
  const name = file.filename ?? `${safeFileName(fallbackTitle)}.${extension}`;
  const url = URL.createObjectURL(file.blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.rel = 'noopener';
  link.hidden = true;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return name;
}
