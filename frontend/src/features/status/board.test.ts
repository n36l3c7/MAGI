import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { makeProvider, makeStatus } from '../../test/fixtures';
import {
  buildBoard,
  buildIndicators,
  buildModules,
  clip,
  computeVerdict,
  formatClock,
  LEVEL_CLASS,
  levelWord,
  orderModules,
  providersFromList,
} from './board';
import { detailedStatus } from './testing';

describe('status words and colours', () => {
  it('maps every level to a written word and one colour class', () => {
    expect(levelWord('operational')).toBe('Operativo');
    expect(levelWord('degraded')).toBe('Degradato');
    expect(levelWord('down')).toBe('Fermo');
    expect(levelWord('unknown')).toBe('Sconosciuto');
    expect(LEVEL_CLASS).toEqual({
      operational: 'ok',
      degraded: 'degraded',
      down: 'down',
      unknown: 'unknown',
    });
  });

  it('keeps near-black text at 4.5:1 or better on all three status colours', () => {
    const css = readFileSync(join(__dirname, '../../styles/tokens.css'), 'utf8');
    const hex = (name: string) => new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`).exec(css)![1]!;
    const lum = (h: string) => {
      const [r, g, b] = [1, 3, 5].map((i) => {
        const c = parseInt(h.slice(i, i + 2), 16) / 255;
        return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
      }) as [number, number, number];
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const ink = lum(hex('color-on-accent'));
    for (const name of ['color-status-ok', 'color-status-degraded', 'color-status-down']) {
      expect((lum(hex(name)) + 0.05) / (ink + 0.05)).toBeGreaterThanOrEqual(4.5);
    }
  });
});

describe('computeVerdict', () => {
  it('counts operational modules and writes the verdict', () => {
    const v = computeVerdict(makeStatus({ melchior: { status: 'degraded' } }));
    expect(v).toMatchObject({ level: 'degraded', operational: 2, total: 3 });
    expect(v.title).toBe('Sistema degradato');
    expect(v.count).toBe('2 su 3 operativi');
  });

  it('has no count without an answer', () => {
    const v = computeVerdict(undefined);
    expect(v.level).toBe('unknown');
    expect(v.count).toBeNull();
    expect(v.title).toBe('Stato non disponibile');
  });

  it('is down when a module is down', () => {
    expect(computeVerdict(makeStatus({ casper: { status: 'down' } })).title).toBe('Sistema fermo');
  });
});

describe('modules', () => {
  it('lists the failing module first, the rest in canonical order', () => {
    const modules = buildModules(makeStatus({ balthasar: { status: 'degraded' } }));
    expect(orderModules(modules).map((m) => m.id)).toEqual(['balthasar', 'casper', 'melchior']);
    const two = buildModules(
      makeStatus({ balthasar: { status: 'degraded' }, melchior: { status: 'down' } }),
    );
    expect(orderModules(two).map((m) => m.id)).toEqual(['melchior', 'balthasar', 'casper']);
  });

  it('takes at most two real facts per module, none without details', () => {
    expect(buildModules(makeStatus()).every((m) => m.facts.length === 0)).toBe(true);
    const detailed = buildModules(detailedStatus());
    for (const m of detailed) expect(m.facts.length).toBeLessThanOrEqual(2);
    expect(detailed[0]!.facts).toEqual(['Database raggiungibile', 'Migrazioni aggiornate']);
    expect(detailed[1]!.facts).toEqual(['Embedding caricato', 'Coda 0 · errori 2']);
    expect(detailed[2]!.facts).toEqual(['Provider 1/2 operativi', 'Locale: Fermo']);
  });

  it('is unknown, with no reason, while there is no answer', () => {
    const [casper] = buildModules(undefined);
    expect(casper).toMatchObject({ level: 'unknown', word: 'Sconosciuto', reason: null });
  });
});

describe('indicators', () => {
  it('without details are the three module verdicts', () => {
    const rows = buildIndicators(makeStatus({ melchior: { status: 'degraded' } }));
    expect(rows.map((r) => [r.label, r.level])).toEqual([
      ['Casper', 'operational'],
      ['Melchior', 'degraded'],
      ['Balthasar', 'operational'],
    ]);
  });

  it('with details are one per real check, with bar length by level', () => {
    const data = detailedStatus();
    const board = buildBoard({ data, query: 'success' });
    const labels = board.indicators.map((i) => i.label);
    expect(labels).toEqual([
      'Database',
      'Migrazioni',
      'Embedding',
      'Indicizzatore',
      'Coda',
      'Errori',
      'Claude',
      'Locale',
    ]);
    const byId = Object.fromEntries(board.indicators.map((i) => [i.id, i]));
    expect(byId['database']).toMatchObject({ level: 'operational', fill: 1 });
    expect(byId['errors']).toMatchObject({ level: 'degraded' });
    expect(byId['provider-local']).toMatchObject({ level: 'down', word: 'Fermo' });
    expect(byId['provider-local']!.fill).toBeLessThan(0.5);
  });

  it('marks an unreachable database as down and unknown migrations as unknown', () => {
    const data = makeStatus({
      detailed: true,
      casper: { status: 'down', details: { database: 'down' } },
    });
    const rows = buildIndicators(data);
    expect(rows.find((r) => r.id === 'database')?.level).toBe('down');
    expect(rows.find((r) => r.id === 'migrations')?.level).toBe('unknown');
    expect(rows.find((r) => r.id === 'migrations')?.fill).toBe(0);
  });
});

describe('board model', () => {
  it('reports loading, error and ready', () => {
    expect(buildBoard({ data: undefined, query: 'pending' }).state).toBe('loading');
    expect(buildBoard({ data: undefined, query: 'error' }).state).toBe('error');
    expect(buildBoard({ data: makeStatus(), query: 'success' }).state).toBe('ready');
  });

  it('collects the written failure of each module that is not operational', () => {
    const board = buildBoard({
      data: makeStatus({
        balthasar: { status: 'down', label: 'No model provider is usable' },
      }),
      query: 'success',
    });
    expect(board.failures).toEqual([
      { id: 'balthasar', name: 'Balthasar', reason: 'Nessun provider di modelli è utilizzabile.' },
    ]);
  });

  it('falls back to the provider list for members without details', () => {
    const list = [
      makeProvider({ id: 'claude', display_name: 'Claude' }),
      makeProvider({ id: 'off', display_name: 'Spento', enabled: false }),
    ];
    expect(providersFromList(list).map((p) => p.name)).toEqual(['Claude']);
    const board = buildBoard({ data: makeStatus(), query: 'success', providerList: list });
    expect(board.providers.map((p) => p.name)).toEqual(['Claude']);
  });
});

describe('small helpers', () => {
  it('clips long lines with an ellipsis', () => {
    expect(clip('abc', 5)).toBe('abc');
    expect(clip('abcdefgh', 5)).toBe('abcd…');
  });

  it('formats the check time as HH:MM:SS', () => {
    expect(formatClock('2026-12-21T10:15:00Z')).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    expect(formatClock(null)).toBe('--:--:--');
  });
});
