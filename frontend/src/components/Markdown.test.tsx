import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { Markdown, safeUrl } from './Markdown';

function renderMd(source: string) {
  return render(<Markdown>{source}</Markdown>);
}

describe('Markdown safety', () => {
  it('does not create script elements and shows the markup as text', () => {
    const { container } = renderMd('Prima\n\n<script>window.__pwned = true</script>\n\nDopo');
    expect(container.querySelector('script')).toBeNull();
    expect((window as unknown as Record<string, unknown>)['__pwned']).toBeUndefined();
  });

  it('does not render raw HTML elements', () => {
    const { container } = renderMd(
      '<div id="x" onclick="alert(1)">hi</div> <iframe src="https://evil.test"></iframe> <style>*{display:none}</style> <b>bold</b>',
    );
    expect(container.querySelector('div#x')).toBeNull();
    expect(container.querySelector('iframe')).toBeNull();
    expect(container.querySelector('style')).toBeNull();
    expect(container.querySelector('b')).toBeNull();
    expect(container.querySelector('[onclick]')).toBeNull();
  });

  it('does not render <img onerror> from raw HTML', () => {
    const { container } = renderMd('<img src="x" onerror="window.__pwned=1">');
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('[onerror]')).toBeNull();
  });

  it('never loads Markdown images: they become links with the alt text', () => {
    const { container } = renderMd('![logo aziendale](https://tracker.test/pixel.png?u=1)');
    expect(container.querySelector('img')).toBeNull();
    const link = screen.getByRole('link', { name: /logo aziendale/ });
    expect(link).toHaveAttribute('href', 'https://tracker.test/pixel.png?u=1');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveAttribute('target', '_blank');
  });

  it('turns an image with an unsafe source into plain text', () => {
    const { container } = renderMd('![alt text](javascript:alert(1))');
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('a')).toBeNull();
    expect(container).toHaveTextContent('alt text');
  });

  it.each([
    'javascript:alert(1)',
    'JaVaScRiPt:alert(1)',
    ' javascript:alert(1)',
    'java\tscript:alert(1)',
    'java&#x09;script:alert(1)',
    'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==',
    'vbscript:msgbox(1)',
    'file:///etc/passwd',
    '//evil.test/x',
  ])('drops the link target %s', (target) => {
    const { container } = renderMd(`[clic](${target})`);
    const anchor = container.querySelector('a');
    expect(anchor).toBeNull();
    expect(container).toHaveTextContent('clic');
  });

  it('opens allowed links safely', () => {
    renderMd(
      '[sito](https://example.test/a?b=1) [mail](mailto:soc@example.test) [ancora](#sezione)',
    );
    const site = screen.getByRole('link', { name: 'sito' });
    expect(site).toHaveAttribute('href', 'https://example.test/a?b=1');
    expect(site).toHaveAttribute('target', '_blank');
    expect(site).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByRole('link', { name: 'mail' })).toHaveAttribute(
      'href',
      'mailto:soc@example.test',
    );
    expect(screen.getByRole('link', { name: 'ancora' })).not.toHaveAttribute('target');
  });

  it('does not make autolinks of dangerous schemes', () => {
    const { container } = renderMd('<javascript:alert(1)>');
    expect(container.querySelector('a')).toBeNull();
  });

  it('renders code blocks, tables and lists', () => {
    const { container } = renderMd(
      '```sh\nnmap -sV 10.0.0.1\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- uno\n- due',
    );
    expect(container.querySelector('pre code')).toHaveTextContent('nmap -sV 10.0.0.1');
    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
  });
});

describe('safeUrl', () => {
  it.each([
    ['https://a.test', 'https://a.test'],
    ['http://a.test/x', 'http://a.test/x'],
    ['mailto:a@b.test', 'mailto:a@b.test'],
    ['/relative/path', '/relative/path'],
    ['relative/path', 'relative/path'],
    ['#frag', '#frag'],
    ['?q=1', '?q=1'],
    ['javascript:1', ''],
    ['data:text/plain,hi', ''],
    ['ftp://a.test', ''],
    ['//a.test', ''],
    ['x:y', ''],
  ])('%s -> %s', (input, expected) => {
    expect(safeUrl(input)).toBe(expected);
  });
});

describe('Markdown citations', () => {
  const citations = {
    labels: ['S1'],
    render: (label: string) => <button type="button">chip {label}</button>,
  };

  it('draws known markers with the caller element and leaves unknown ones as text', () => {
    render(<Markdown citations={citations}>{'Vedi [S1] e [S9], `[S1]` resta.'}</Markdown>);
    expect(screen.getAllByRole('button', { name: 'chip S1' })).toHaveLength(1);
    expect(screen.getByText(/\[S9\]/)).toBeInTheDocument();
  });

  it('keeps every safety rule and drops in-page anchors from model output', () => {
    const { container } = render(
      <Markdown citations={citations}>
        {'<script>1</script> [x](javascript:alert(1)) [y](#top) ![i](https://t.test/p.png)'}
      </Markdown>,
    );
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('a[href^="javascript"]')).toBeNull();
    expect(container.querySelector('a[href="#top"]')).toBeNull();
  });
});
