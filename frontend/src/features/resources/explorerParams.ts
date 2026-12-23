import { useCallback, useMemo } from 'react';
import { useSearchParams } from 'react-router-dom';
import type { DocumentSortField } from '../../api/types';
import type { SortState } from '../../components';
import {
  DEFAULT_SORT,
  PAGE_SIZE,
  SORT_FIELDS,
  type ExplorerFilters,
  type VisibilityFilter,
} from './explorerQuery';

export interface SearchState {
  query: string;
  collection: string;
  group: boolean;
}

/** Filters, sort, page and search of the explorer live in the URL: links and Back work. */
export function useExplorerParams() {
  const [params, setParams] = useSearchParams();

  const filters = useMemo<ExplorerFilters>(() => {
    const vis = params.get('vis');
    return {
      collection: params.get('c') ?? '',
      docType: params.get('type') ?? '',
      tlp: params.get('tlp') ?? '',
      visibility: (vis === 'personal' || vis === 'shared' ? vis : '') as VisibilityFilter,
      tag: params.get('tag') ?? '',
      title: params.get('title') ?? '',
      review: ['due', 'overdue', 'none'].includes(params.get('review') ?? '')
        ? params.get('review')!
        : '',
    };
  }, [params]);

  /** The open folder of the selected collection; empty at its top. */
  const folder = filters.collection ? (params.get('f') ?? '') : '';

  const sort = useMemo<SortState>(() => {
    const key = params.get('sort');
    if (!key || !SORT_FIELDS.includes(key as DocumentSortField)) return DEFAULT_SORT;
    return { key, direction: params.get('dir') === 'asc' ? 'asc' : 'desc' };
  }, [params]);

  const offset = Math.max(0, Number(params.get('o')) || 0);
  const page = Math.floor(offset / PAGE_SIZE) * PAGE_SIZE;

  const search = useMemo<SearchState | null>(() => {
    const query = params.get('s');
    if (query === null || query.trim() === '') return null;
    return { query, collection: params.get('sc') ?? '', group: params.get('sg') === '1' };
  }, [params]);

  const update = useCallback(
    (changes: Record<string, string | null>, options: { keepOffset?: boolean } = {}) => {
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          for (const [key, value] of Object.entries(changes)) {
            if (value === null || value === '') next.delete(key);
            else next.set(key, value);
          }
          if (!options.keepOffset) next.delete('o');
          return next;
        },
        { replace: true },
      );
    },
    [setParams],
  );

  const setFilter = useCallback(
    (name: keyof ExplorerFilters, value: string) => {
      const keys: Record<keyof ExplorerFilters, string> = {
        collection: 'c',
        docType: 'type',
        tlp: 'tlp',
        visibility: 'vis',
        tag: 'tag',
        title: 'title',
        review: 'review',
      };
      // A folder belongs to one collection: choosing another one leaves it.
      update({ [keys[name]]: value ?? '', ...(name === 'collection' ? { f: null } : {}) });
    },
    [update],
  );

  const setSort = useCallback(
    (next: SortState) => update({ sort: next.key, dir: next.direction }),
    [update],
  );

  const setOffset = useCallback(
    (value: number) => update({ o: value > 0 ? String(value) : null }, { keepOffset: true }),
    [update],
  );

  const clearFilters = useCallback(
    () =>
      update({
        type: null,
        tlp: null,
        vis: null,
        tag: null,
        title: null,
        review: null,
        sort: null,
        dir: null,
      }),
    [update],
  );

  const setSearch = useCallback(
    (next: SearchState | null) =>
      update({
        s: next ? next.query : null,
        sc: next?.collection ?? null,
        sg: next?.group ? '1' : null,
      }),
    [update],
  );

  return {
    filters,
    folder,
    sort,
    offset: page,
    search,
    setFilter,
    setSort,
    setOffset,
    clearFilters,
    setSearch,
  };
}
