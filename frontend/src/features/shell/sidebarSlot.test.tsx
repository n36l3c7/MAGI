import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { SidebarSlotLink } from './SidebarSlot';

function current(address: string, anyQuery = false): string[] {
  const view = render(
    <MemoryRouter initialEntries={[address]}>
      <SidebarSlotLink to="/resources" anyQuery={anyQuery}>
        Tutti
      </SidebarSlotLink>
      <SidebarSlotLink to="/resources?review=overdue">Da rivedere</SidebarSlotLink>
      <SidebarSlotLink to="/resources?review=due">In scadenza</SidebarSlotLink>
    </MemoryRouter>,
  );
  const names = screen
    .getAllByRole('link')
    .filter((link) => link.getAttribute('aria-current') === 'page')
    .map((link) => link.textContent ?? '');
  view.unmount();
  return names;
}

describe('SidebarSlotLink: the current page', () => {
  it('follows the query string', () => {
    expect(current('/resources')).toEqual(['Tutti']);
    expect(current('/resources?review=overdue&sort=review_by')).toEqual(['Da rivedere']);
    expect(current('/resources?review=due')).toEqual(['In scadenza']);
    expect(current('/resources?c=c1')).toEqual([]);
  });

  it('can stand for the whole page', () => {
    expect(current('/resources?c=c1', true)).toEqual(['Tutti']);
  });
});
