/** Routes of the Resources section. */
export const resourcePaths = {
  root: '/risorse',
  trash: '/risorse/cestino',
  tlp: '/risorse/politica-tlp',
  newDocument: '/risorse/nuovo',
  import: '/risorse/importa',
  reviews: '/risorse/revisioni',
  review: (id: string) => `/risorse/revisioni/${id}`,
  document: (id: string, tab?: string) => `/risorse/documenti/${id}${tab ? `?tab=${tab}` : ''}`,
  collection: (id: string) => `/risorse?c=${encodeURIComponent(id)}`,
  folder: (collectionId: string, folderId: string | null) =>
    `/risorse?c=${encodeURIComponent(collectionId)}` +
    (folderId ? `&f=${encodeURIComponent(folderId)}` : ''),
} as const;
