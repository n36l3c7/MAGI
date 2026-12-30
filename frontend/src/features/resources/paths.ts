/** Routes of the Resources section. */
export const resourcePaths = {
  root: '/resources',
  trash: '/resources/trash',
  tlp: '/resources/tlp-policy',
  newDocument: '/resources/new',
  import: '/resources/import',
  reviews: '/resources/reviews',
  review: (id: string) => `/resources/reviews/${id}`,
  document: (id: string, tab?: string) => `/resources/documents/${id}${tab ? `?tab=${tab}` : ''}`,
  collection: (id: string) => `/resources?c=${encodeURIComponent(id)}`,
  folder: (collectionId: string, folderId: string | null) =>
    `/resources?c=${encodeURIComponent(collectionId)}` +
    (folderId ? `&f=${encodeURIComponent(folderId)}` : ''),
} as const;
