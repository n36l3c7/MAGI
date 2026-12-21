/** Routes of the Resources section. */
export const resourcePaths = {
  root: '/risorse',
  trash: '/risorse/cestino',
  tlp: '/risorse/politica-tlp',
  newDocument: '/risorse/nuovo',
  import: '/risorse/importa',
  document: (id: string, tab?: string) => `/risorse/documenti/${id}${tab ? `?tab=${tab}` : ''}`,
  collection: (id: string) => `/risorse?c=${encodeURIComponent(id)}`,
} as const;
