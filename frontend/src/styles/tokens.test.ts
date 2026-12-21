import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const css = readFileSync(join(__dirname, 'tokens.css'), 'utf8');

function token(name: string): string {
  const match = new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`).exec(css);
  if (!match) throw new Error(`Token --${name} not found`);
  return match[1]!;
}

function luminance(hex: string): number {
  const channels = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const [r, g, b] = channels.map((c) =>
    c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4,
  ) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

describe('design tokens', () => {
  it('match the palette of the style guide', () => {
    expect(token('color-bg')).toBe('#151515');
    expect(token('color-sidebar')).toBe('#111111');
    expect(token('color-surface')).toBe('#1c1c1c');
    expect(token('color-line')).toBe('#2a2a2a');
    expect(token('color-text')).toBe('#ececec');
    expect(token('color-text-muted')).toBe('#a3a3a3');
    expect(token('color-status-ok')).toBe('#6ee7a0');
    expect(token('color-status-degraded')).toBe('#fbbf24');
    expect(token('color-status-down')).toBe('#ef4444');
    expect(token('color-black')).toBe('#000000');
  });

  const surfaces = [
    'color-bg',
    'color-sidebar',
    'color-surface',
    'color-surface-hover',
    'color-black',
  ];
  const texts = ['color-text', 'color-text-muted'];

  it.each(texts.flatMap((text) => surfaces.map((surface) => [text, surface] as const)))(
    '%s on %s has at least 4.5:1',
    (text, surface) => {
      expect(contrast(token(text), token(surface))).toBeGreaterThanOrEqual(4.5);
    },
  );

  // Status colours paint shapes (dots, hexagons): graphics need 3:1. The words next to
  // them use the text colours above, because the "down" red does not reach 4.5:1 as text.
  it.each(['color-status-ok', 'color-status-degraded', 'color-status-down'])(
    'status colour %s has at least 3:1 as a graphic on every surface',
    (status) => {
      for (const surface of surfaces) {
        expect(contrast(token(status), token(surface))).toBeGreaterThanOrEqual(3);
      }
    },
  );

  it('inverse text on the light text colour (primary buttons) has at least 4.5:1', () => {
    expect(contrast(token('color-text-inverse'), token('color-text'))).toBeGreaterThanOrEqual(4.5);
  });

  it('control borders have at least 3:1 against the surfaces they sit on', () => {
    for (const surface of ['color-bg', 'color-surface', 'color-sidebar', 'color-black']) {
      expect(contrast(token('color-control'), token(surface))).toBeGreaterThanOrEqual(3);
    }
  });
});
