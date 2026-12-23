/** Largest page these lists accept. */
export const MAX_PAGE = 500;

interface Listed<T> {
  items?: T[] | null;
  total?: number;
}

/**
 * Reads a `limit`/`offset` list to its end, so that nothing past the first page is silently
 * left out. The other fields of the first answer are kept.
 */
export async function allPages<T, R extends Listed<T> = Listed<T>>(
  read: (params: { limit: number; offset: number }) => Promise<R>,
): Promise<R & { items: T[] }> {
  const first = await read({ limit: MAX_PAGE, offset: 0 });
  // Some collections come as a bare list: there is nothing more to ask.
  if (Array.isArray(first)) return { items: first as T[] } as R & { items: T[] };
  const items = [...(first.items ?? [])];
  while (items.length < (first.total ?? 0)) {
    const next = await read({ limit: MAX_PAGE, offset: items.length });
    if (!next.items?.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}
