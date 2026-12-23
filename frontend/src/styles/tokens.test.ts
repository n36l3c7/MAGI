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
    expect(token('color-sidebar')).toBe('#0e0e0e');
    expect(token('color-surface')).toBe('#1c1c1c');
    expect(token('color-line')).toBe('#2a2a2a');
    expect(token('color-text')).toBe('#ececec');
    expect(token('color-text-muted')).toBe('#a3a3a3');
    expect(token('color-status-ok')).toBe('#6ee7a0');
    expect(token('color-status-degraded')).toBe('#fbbf24');
    expect(token('color-status-down')).toBe('#ef4444');
    expect(token('color-black')).toBe('#000000');
    expect(token('color-orange')).toBe('#ff8a1f');
    expect(token('color-teal')).toBe('#58c9b9');
    expect(token('color-surface-2')).toBe('#232323');
  });

  const surfaces = [
    'color-bg',
    'color-sidebar',
    'color-surface',
    'color-surface-hover',
    'color-surface-2',
    'color-black',
  ];
  const texts = ['color-text', 'color-text-muted', 'color-text-faint'];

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

  // The orange is text (page titles, citations, the "new session" button) on these surfaces.
  it.each(['color-bg', 'color-sidebar', 'color-surface', 'color-surface-2', 'color-black'])(
    'orange text on %s has at least 4.5:1',
    (surface) => {
      expect(contrast(token('color-orange'), token(surface))).toBeGreaterThanOrEqual(4.5);
    },
  );

  // Black text sits on the orange (primary button, active phase) and on the status plates.
  it.each(['color-orange', 'color-status-ok', 'color-status-degraded', 'color-status-down'])(
    'dark text on %s has at least 4.5:1',
    (fill) => {
      expect(contrast(token('color-on-accent'), token(fill))).toBeGreaterThanOrEqual(4.5);
    },
  );

  it('the teal rules and the dim orange border are graphics: 3:1 on the background', () => {
    expect(contrast(token('color-teal'), token('color-bg'))).toBeGreaterThanOrEqual(3);
    expect(contrast(token('color-orange-dim'), token('color-bg'))).toBeGreaterThanOrEqual(3);
  });

  it('the focus ring is orange and visible on every surface (3:1)', () => {
    expect(css).toMatch(/--focus-ring:\s*2px solid var\(--color-orange\)/);
    for (const surface of surfaces) {
      expect(contrast(token('color-orange'), token(surface))).toBeGreaterThanOrEqual(3);
    }
  });

  it('the colours of highlighted code read on the code background', () => {
    for (const name of ['color-text', 'color-orange', 'color-teal', 'color-text-faint']) {
      expect(contrast(token(name), token('color-black'))).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('destructive text is readable on every surface', () => {
    for (const surface of surfaces) {
      expect(contrast(token('color-danger-text'), token(surface))).toBeGreaterThanOrEqual(4.5);
    }
  });

  /** `rgb(r g b / a)` token composited over an opaque surface. */
  function over(tint: string, surface: string): string {
    const match = new RegExp(`--${tint}:\\s*rgb\\((\\d+) (\\d+) (\\d+) / ([\\d.]+)\\)`).exec(css);
    if (!match) throw new Error(`Tint --${tint} not found`);
    const alpha = Number(match[4]);
    const base = token(surface);
    return `#${[0, 1, 2]
      .map((i) => {
        const under = parseInt(base.slice(1 + i * 2, 3 + i * 2), 16);
        const mixed = Math.round(Number(match[i + 1]) * alpha + under * (1 - alpha));
        return mixed.toString(16).padStart(2, '0');
      })
      .join('')}`;
  }

  // Hover (6 %) keeps every text colour; selected (12 %) rows lift faint text to muted.
  it.each(['color-bg', 'color-surface', 'color-surface-deep', 'color-black'])(
    'text stays readable on the tinted %s',
    (surface) => {
      for (const text of texts) {
        expect(contrast(token(text), over('tint-orange', surface))).toBeGreaterThanOrEqual(4.5);
        expect(contrast(token(text), over('tint-teal', surface))).toBeGreaterThanOrEqual(4.5);
      }
      for (const text of ['color-text', 'color-text-muted', 'color-orange']) {
        expect(contrast(token(text), over('tint-orange-strong', surface))).toBeGreaterThanOrEqual(
          4.5,
        );
      }
    },
  );

  it('the dim orange label colour reads on panels', () => {
    for (const surface of [...surfaces, 'color-surface-deep']) {
      expect(contrast(token('color-orange-label'), token(surface))).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('uses the angular radius everywhere', () => {
    for (const name of ['radius-sm', 'radius', 'radius-md', 'radius-lg']) {
      expect(css).toMatch(new RegExp(`--${name}:\\s*2px`));
    }
  });

  it('controls grow to 44 px on touch screens', () => {
    expect(css).toMatch(/@media \(pointer: coarse\)[\s\S]*--target:\s*var\(--control-lg\)/);
  });
});
