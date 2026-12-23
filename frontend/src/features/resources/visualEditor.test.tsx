import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { D_RUNBOOK } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';
import { MarkdownEditor } from './MarkdownEditor';
import { createEngine } from './visual/engine';

/** Varied Markdown, written in ways a normalising serializer would rewrite. */
const FIXTURE = `Titolo
======

Un *corsivo*, __grassetto__, ~~barrato~~ e \`codice\`.
Seconda riga con svc_backup, C:\\temp\\a_b e [S1].

* uno
* due
    * annidato

1) primo
2) secondo

- [ ] da fare
- [x] fatto

> citazione

\`\`\`bash
ls -la
\`\`\`

| Host | IP |
|:-----|---:|
| dc01 | 10.0.0.1 |

***

[sito](https://example.com "titolo") e https://example.com/a_b
`;

// jsdom has no layout: the editor asks for rectangles to scroll the cursor into view.
const noRects = () => [] as unknown as DOMRectList;
for (const target of [Range.prototype, Text.prototype, Element.prototype]) {
  Object.assign(target, {
    getClientRects: noRects,
    getBoundingClientRect: () => new DOMRect(),
  });
}

const onChange = vi.fn<(value: string) => void>();

function Harness({ initial }: { initial: string }) {
  const [value, setValue] = useState(initial);
  return (
    <>
      <MarkdownEditor
        value={value}
        onChange={(next) => {
          onChange(next);
          setValue(next);
        }}
      />
      <button type="button" onClick={() => setValue(initial)}>
        reset
      </button>
      <output data-testid="value">{value}</output>
    </>
  );
}

const stored = () => screen.getByTestId('value').textContent;

async function openVisual(initial: string) {
  const user = userEvent.setup();
  onChange.mockClear();
  render(<Harness initial={initial} />);
  await user.click(screen.getByRole('button', { name: 'Visuale' }));
  const box = await screen.findByRole('textbox', { name: 'Editor visuale' });
  const toolbar = screen.getByRole('toolbar', { name: 'Formattazione del testo' });
  const tool = (name: string) => within(toolbar).getByRole('button', { name });
  await waitFor(() => expect(screen.queryByText(/Caricamento dell’editor/)).toBeNull());
  return { user, box, tool };
}

async function engineFor(value: string) {
  const root = document.createElement('div');
  document.body.append(root);
  const changes: string[] = [];
  const engine = await createEngine({
    root,
    value,
    onChange: (next) => changes.push(next),
    editable: () => true,
    attributes: {},
  });
  return {
    engine,
    changes,
    end: async () => {
      await engine.destroy();
      root.remove();
    },
  };
}

describe('visual mode round trip', () => {
  it('does not change the stored Markdown until something is edited', async () => {
    const { user } = await openVisual(FIXTURE);
    expect(screen.queryByText(/non può conservare/)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Markdown' }));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByLabelText('Testo in Markdown')).toHaveValue(FIXTURE);
  });

  it('rewrites only the edited block, and gives the original back on undo', async () => {
    const { engine, changes, end } = await engineFor(FIXTURE);
    expect(engine.lossy).toBe(false);
    const { view } = engine;
    act(() => view.dispatch(view.state.tr.insertText('Nuovo_host ', 1)));
    expect(changes.at(-1)).toContain('Nuovo_host Titolo');
    // Everything after the heading keeps the way it was written.
    const rest = FIXTURE.slice(FIXTURE.indexOf('Un *corsivo*'));
    expect(changes.at(-1)!.endsWith(rest)).toBe(true);
    act(() => view.dispatch(view.state.tr.delete(1, 1 + 'Nuovo_host '.length)));
    expect(changes.at(-1)).toBe(FIXTURE);
    await end();
  });

  it.each([
    ['raw HTML', 'testo <b>grassetto</b>\n'],
    ['an HTML block', '<div>\n\nx\n\n</div>\n'],
    ['footnotes', 'vedi[^1]\n\n[^1]: nota\n'],
    ['reference links', '[sito][a]\n\n[a]: https://example.com\n'],
    ['front matter', '---\ntitle: x\n---\n\ntesto\n'],
    ['text after the language of a code block', '```js title=x\n1\n```\n'],
  ])('refuses to rewrite %s', async (_name, value) => {
    const { engine, changes, end } = await engineFor(value);
    expect(engine.lossy).toBe(true);
    expect(engine.view.editable).toBe(false);
    expect(changes).toEqual([]);
    await end();
  });

  it('shows the notice, stays read only and leads back to Markdown', async () => {
    const value = 'a <span>b</span>\n';
    const { user, tool } = await openVisual(value);
    expect(await screen.findByText(/non può conservare/)).toBeInTheDocument();
    expect(tool('Grassetto')).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'Passa a Markdown' }));
    expect(screen.getByLabelText('Testo in Markdown')).toHaveValue(value);
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe('visual mode editing', () => {
  it('remembers the chosen mode', async () => {
    const { user } = await openVisual('ciao\n');
    expect(window.localStorage.getItem('magi.editor.mode')).toBe('visual');
    await user.click(screen.getByRole('button', { name: 'Markdown' }));
    expect(window.localStorage.getItem('magi.editor.mode')).toBe('markdown');
  });

  it.each([
    ['Titolo 2', '## ciao'],
    ['Lista puntata', '- ciao'],
    ['Lista numerata', '1. ciao'],
    ['Lista di attività', '- [ ] ciao'],
    ['Citazione', '> ciao'],
    ['Blocco di codice', '```\nciao\n```'],
  ])('writes %s as Markdown', async (name, expected) => {
    const { user, tool } = await openVisual('ciao\n');
    await user.click(tool(name));
    await waitFor(() => expect(stored()!.trim()).toBe(expected));
  });

  it('inserts a table and a rule', async () => {
    const { user, tool } = await openVisual('');
    await user.click(tool('Inserisci tabella'));
    await waitFor(() => expect(stored()).toMatch(/\|.*\|\n\|[\s:|-]+\|\n\|/));
    expect(tool('Aggiungi riga')).toBeInTheDocument();
  });

  it('asks for a link with Ctrl+K and refuses scripts', async () => {
    const { user, box } = await openVisual('ciao\n');
    // The keys are not passed on to the command palette.
    expect(fireEvent.keyDown(box, { key: 'k', ctrlKey: true })).toBe(false);
    const address = await screen.findByLabelText('Indirizzo del collegamento');
    await user.type(address, 'javascript:alert(1){Enter}');
    expect(screen.getByRole('alert')).toHaveTextContent('Indirizzo non ammesso');
    expect(onChange).not.toHaveBeenCalled();
    await user.clear(address);
    await user.type(address, 'https://example.com{Enter}');
    await waitFor(() => expect(stored()).toContain('<https://example.com>'));
  });

  it('keeps unsafe links and images inert', async () => {
    const { box } = await openVisual(
      '[x](javascript:alert(1)) ![logo](https://example.com/a.png)\n',
    );
    expect(box.querySelector('a')).not.toHaveAttribute('href');
    expect(box.querySelector('img:not(.ProseMirror-separator)')).toBeNull();
    expect(box).toHaveTextContent('Immagine: logo');
    expect(onChange).not.toHaveBeenCalled();
  });

  it('offers the toolbar actions on right click', async () => {
    const { user, box } = await openVisual('ciao\n');
    fireEvent.contextMenu(box);
    const menu = await screen.findByRole('menu', { name: 'Formattazione' });
    expect(within(menu).getByRole('menuitem', { name: /Grassetto/ })).toBeInTheDocument();
    await user.click(within(menu).getByRole('menuitem', { name: 'Titolo 1' }));
    await waitFor(() => expect(stored()!.trim()).toBe('# ciao'));
  });

  it('follows a text replaced from outside', async () => {
    const { user, box, tool } = await openVisual('ciao\n');
    await user.click(tool('Titolo 1'));
    await user.click(screen.getByRole('button', { name: 'reset' }));
    await waitFor(() => expect(box.isConnected).toBe(false));
    const fresh = await screen.findByRole('textbox', { name: 'Editor visuale' });
    expect(fresh.querySelector('h1')).toBeNull();
    expect(stored()).toBe('ciao\n');
  });
});

describe('visual mode in the document page', () => {
  it('saves an edit as the content of a new version', async () => {
    window.localStorage.setItem('magi.editor.mode', 'visual');
    const user = userEvent.setup();
    const { state } = renderResources(`/risorse/documenti/${D_RUNBOOK}?tab=edit`);
    const toolbar = await screen.findByRole('toolbar', { name: 'Formattazione del testo' });
    await waitFor(() => expect(screen.queryByText(/Caricamento dell’editor/)).toBeNull());
    const save = screen.getByRole('button', { name: 'Salva una nuova versione' });
    expect(save).toBeDisabled();
    await user.click(within(toolbar).getByRole('button', { name: 'Citazione' }));
    expect(await screen.findByText('Modifiche non salvate')).toBeInTheDocument();
    await user.click(save);
    expect(await screen.findByText(/Salvato come versione/)).toBeInTheDocument();
    expect(state.documents.find((d) => d.id === D_RUNBOOK)!.content).toMatch(/^> /);
  });
});
