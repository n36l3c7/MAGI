import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { entityMatcher } from './entityMarks';
import { Markdown } from './Markdown';

const ENTITIES = [
  { type: 'ip', value: '10.0.0.1' },
  { type: 'domain', value: 'evil.example' },
  { type: 'url', value: 'http://evil.example/payload' },
  { type: 'email', value: 'boss@evil.example' },
  { type: 'cve', value: 'CVE-2026-0001' },
];

const found = (text: string) =>
  entityMatcher(ENTITIES)(text).map((m) => [text.slice(m.start, m.end), ENTITIES[m.index]!.type]);

function draw(text: string) {
  return render(
    <Markdown
      entities={{
        items: ENTITIES,
        render: (entity, children) => <button data-type={entity.type}>{children}</button>,
      }}
    >
      {text}
    </Markdown>,
  );
}

describe('entity matching', () => {
  it('knows the defanged and upper-case forms, and takes the longest indicator', () => {
    expect(found('10[.]0[.]0[.]1, EVIL(.)example and boss[at]evil[.]example.')).toEqual([
      ['10[.]0[.]0[.]1', 'ip'],
      ['EVIL(.)example', 'domain'],
      ['boss[at]evil[.]example', 'email'],
    ]);
    expect(found('see hxxp://evil[.]example/payload and cve-2026-0001')).toEqual([
      ['hxxp://evil[.]example/payload', 'url'],
      ['cve-2026-0001', 'cve'],
    ]);
  });

  it('does not match inside a longer address, name or number', () => {
    expect(found('110.0.0.1 10.0.0.12 10.0.0.1.5 sub.evil.example evil.example.org')).toEqual([]);
    expect(found('CVE-2026-00012')).toEqual([]);
  });
});

describe('entity marks in Markdown', () => {
  it('wraps text without changing it, leaving code and written links alone', () => {
    const text =
      'Blocca **10.0.0.1** e evil[.]example.\n\n`10.0.0.1`\n\n[evil.example](https://a.test)';
    const plain = render(<Markdown>{text}</Markdown>).container.textContent;
    const { container } = draw(text);
    expect(container.lastElementChild?.textContent).toBe(plain);
    expect(screen.getAllByRole('button').map((b) => b.textContent)).toEqual([
      '10.0.0.1',
      'evil[.]example',
    ]);
    expect(container.querySelector('code')?.querySelector('button')).toBeNull();
  });

  it('turns a bare address that is an indicator into the mark, not an external link', () => {
    draw('http://evil.example/payload');
    expect(screen.getByRole('button')).toHaveAttribute('data-type', 'url');
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('cannot be forged by the text', () => {
    draw('[clicca](#entity) <a data-entity="0">x</a>');
    expect(screen.queryByRole('button')).toBeNull();
  });
});
