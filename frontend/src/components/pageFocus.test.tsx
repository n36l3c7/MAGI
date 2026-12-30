import { describe, expect, it } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { PageHeader } from './PageHeader';
import { usePageStart } from './pageFocus';

function Page({ at, loaded }: { at: string; loaded: boolean }) {
  usePageStart(at);
  return (
    <>
      <button type="button">Menu</button>
      {loaded ? <PageHeader title="Status" /> : null}
    </>
  );
}

describe('focus of a page title', () => {
  it('goes to the title of a new page, whatever was pressed to get there', () => {
    fireEvent.keyDown(document.body, { key: 'Enter' });
    render(<Page at="a" loaded />);
    expect(screen.getByRole('heading', { name: 'Status' })).toHaveFocus();
  });

  it('stays where the person put it when the title appears after they acted', () => {
    const { rerender } = render(<Page at="b" loaded={false} />);
    const menu = screen.getByRole('button', { name: 'Menu' });
    fireEvent.pointerDown(menu);
    menu.focus();
    rerender(<Page at="b" loaded />);
    expect(screen.getByRole('heading', { name: 'Status' })).toBeInTheDocument();
    expect(menu).toHaveFocus();
  });

  it('goes to the title again on the next page', () => {
    const { rerender } = render(<Page at="c" loaded={false} />);
    fireEvent.keyDown(document.body, { key: 'x' });
    rerender(<Page at="d" loaded />);
    expect(screen.getByRole('heading', { name: 'Status' })).toHaveFocus();
  });
});
