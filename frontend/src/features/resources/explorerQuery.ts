import { useQuery } from '@tanstack/react-query';
import { documentsApi } from '../../api/resources';
import { queryKeys } from '../../api/keys';
import type {
  DocType,
  DocumentListParams,
  DocumentSortField,
  DocumentSummary,
  DocumentVisibility,
  Page,
  ReviewState,
  Tlp,
} from '../../api/types';
import type { SortState } from '../../components';

export const PAGE_SIZE = 25;
/** Columns the server can order by. */
export const SORT_FIELDS: readonly DocumentSortField[] = [
  'updated_at',
  'title',
  'created_at',
  'doc_type',
  'tlp',
  'review_by',
];

export type VisibilityFilter = '' | 'personal' | 'shared';

export interface ExplorerFilters {
  collection: string;
  docType: string;
  tlp: string;
  visibility: VisibilityFilter;
  tag: string;
  title: string;
  /** `due`, `overdue`, `none` or empty. */
  review?: string;
}

export const DEFAULT_SORT: SortState = { key: 'updated_at', direction: 'desc' };

export const EMPTY_FILTERS: ExplorerFilters = {
  collection: '',
  docType: '',
  tlp: '',
  visibility: '',
  tag: '',
  title: '',
  review: '',
};

export function hasActiveFilters(filters: ExplorerFilters): boolean {
  return Object.entries(filters).some(([key, value]) => key !== 'collection' && Boolean(value));
}

export function serverParams(
  filters: ExplorerFilters,
  sort: SortState,
  deleted: boolean,
): DocumentListParams {
  const params: DocumentListParams = {};
  if (filters.collection) params.collection_id = filters.collection;
  if (filters.docType) params.doc_type = filters.docType as DocType;
  if (filters.tlp) params.tlp = filters.tlp as Tlp;
  if (filters.visibility) params.visibility = filters.visibility as DocumentVisibility;
  if (filters.tag) params.tag = filters.tag;
  if (filters.title) params.q = filters.title;
  if (filters.review) params.review = filters.review as ReviewState;
  if (SORT_FIELDS.includes(sort.key as DocumentSortField)) {
    params.sort = sort.key as DocumentSortField;
    params.order = sort.direction;
  }
  if (deleted) params.deleted = true;
  return params;
}

export interface ExplorerResult {
  items: DocumentSummary[];
  total: number;
}

/** One page of the list, filtered and ordered by the server. */
export function useExplorerDocuments(
  filters: ExplorerFilters,
  sort: SortState,
  offset: number,
  deleted = false,
  folderId?: string,
) {
  const params = {
    ...serverParams(filters, sort, deleted),
    ...(folderId ? { folder_id: folderId } : {}),
    limit: PAGE_SIZE,
    offset,
  };
  return useQuery<ExplorerResult>({
    queryKey: queryKeys.documentList(params),
    queryFn: async ({ signal }) => {
      const page: Page<DocumentSummary> = await documentsApi.list(params, { signal });
      return { items: page.items, total: page.total };
    },
    placeholderData: (previous) => previous,
  });
}
