import { describe, expect, it } from 'vitest';
import { http, HttpResponse } from 'msw';
import { server } from '../test/server';
import { allPages } from './allPages';
import { apiKeysApi } from './apiKeys';
import { evaluationApi } from './resources';

const rows = (n: number) => Array.from({ length: n }, (_, i) => ({ id: String(i) }));

/** A list of `total` rows answered in pages of at most 500. */
const paged = (path: string, total: number) =>
  http.get(`*/api/v1${path}`, ({ request }) => {
    const q = new URL(request.url).searchParams;
    const offset = Number(q.get('offset') ?? 0);
    const limit = Number(q.get('limit') ?? 200);
    return HttpResponse.json({ items: rows(total).slice(offset, offset + limit), total });
  });

describe('allPages', () => {
  it.each([
    ['/api-keys', async () => (await apiKeysApi.list()).items],
    ['/users/u1/api-keys', async () => (await apiKeysApi.ofUser('u1')).items],
    ['/evaluation/cases', async () => (await evaluationApi.cases()).items],
  ])('reads %s to its end', async (path, read) => {
    server.use(paged(path, 1201));
    expect(await read()).toHaveLength(1201);
  });

  it('accepts a bare list and stops on an empty page', async () => {
    const bare = await allPages<number>(() => Promise.resolve([1, 2] as never));
    expect(bare.items).toEqual([1, 2]);
    const short = await allPages<number>(({ offset }) =>
      Promise.resolve({ items: offset ? [] : [1], total: 9 }),
    );
    expect(short.items).toEqual([1]);
  });
});
