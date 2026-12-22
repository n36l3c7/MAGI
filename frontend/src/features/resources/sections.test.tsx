import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { D_RUNBOOK, makeHit } from '../../test/resources/fixtures';
import { renderResources } from '../../test/resources/render';

const ID = 'h-0123456789ab';
const SUB = 'h-ba9876543210';
const headings = [
  { id: ID, level: 1, title: 'Ransomware', path: 'Ransomware', line: 1 },
  { id: SUB, level: 2, title: 'Contenimento', path: 'Ransomware > Contenimento', line: 3 },
];

const withSections = (
  backend: Parameters<NonNullable<Parameters<typeof renderResources>[2]>>[0],
) => {
  const doc = backend.state.documents.find((d) => d.id === D_RUNBOOK)!;
  doc.content = '# Ransomware\r\n\r\n## Contenimento\r\n\r\nIsolare l’host.\r\n';
  doc.headings = headings;
};

const open = (hash = '') =>
  renderResources(`/risorse/documenti/${D_RUNBOOK}${hash}`, undefined, withSections);

describe('document sections', () => {
  it('gives the rendered headings the ids of the server', async () => {
    open();
    expect(await screen.findByRole('heading', { name: 'Contenimento', level: 2 })).toHaveAttribute(
      'id',
      SUB,
    );
  });

  it('brings the section of the address into view and marks it', async () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    open(`#${SUB}`);
    const heading = await screen.findByRole('heading', { name: 'Contenimento', level: 2 });
    await waitFor(() => expect(heading).toHaveAttribute('data-section'));
    expect(heading).toHaveFocus();
    expect(scroll).toHaveBeenCalledWith({ block: 'start' });
  });

  it('outlines the document and copies the link to a section from the right click', async () => {
    const { user, router } = open();
    const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    const outline = within(await screen.findByRole('navigation', { name: 'Indice' }));
    const link = outline.getByRole('link', { name: 'Contenimento' });
    await user.pointer({ keys: '[MouseRight]', target: link });
    await user.click(
      await screen.findByRole('menuitem', { name: 'Copia il collegamento alla sezione' }),
    );
    expect(write).toHaveBeenCalledWith(
      `${window.location.origin}/risorse/documenti/${D_RUNBOOK}#${SUB}`,
    );
    await user.click(link);
    expect(router.state.location.hash).toBe(`#${SUB}`);
  });

  it('opens the outline menu from the keyboard', async () => {
    const { user } = open();
    const outline = within(await screen.findByRole('navigation', { name: 'Indice' }));
    outline.getByRole('link', { name: 'Ransomware' }).focus();
    await user.keyboard('{Shift>}{F10}{/Shift}');
    expect(await screen.findByRole('menuitem', { name: 'Vai alla sezione' })).toBeInTheDocument();
  });

  it('opens a search result at its section, by the id of the hit', async () => {
    const { user, router } = renderResources('/risorse', undefined, ({ state }) => {
      state.hits = [makeHit({ heading_id: SUB })];
    });
    await user.type(await screen.findByLabelText('Cerca nei documenti'), 'host{Enter}');
    const hit = await screen.findByRole('article', { name: 'Runbook ransomware' });
    await user.pointer({ keys: '[MouseRight]', target: hit });
    await user.click(await screen.findByRole('menuitem', { name: 'Apri alla sezione' }));
    await waitFor(() => expect(router.state.location.hash).toBe(`#${SUB}`));
  });
});
