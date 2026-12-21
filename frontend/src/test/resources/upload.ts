import { File as NodeFile } from 'node:buffer';
import { afterEach, beforeEach, vi } from 'vitest';

/** Node's own `FormData`, taken from a parsed body: the one its `fetch` understands. */
const NodeFormData = (
  await new Response('a=b', {
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
  }).formData()
).constructor as typeof FormData;

/**
 * The jsdom environment replaces `FormData` and `File` with versions Node's `fetch` does not
 * recognise, so a multipart body would be sent as text. Tests that upload files use Node's
 * own classes instead, which is also what the browser's `fetch` would see.
 */
export function installNodeMultipart() {
  beforeEach(() => {
    vi.stubGlobal('FormData', NodeFormData);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });
}

export function makeUpload(name: string, content = 'contenuto', type = 'text/plain'): File {
  return new NodeFile([content], name, { type }) as unknown as File;
}
