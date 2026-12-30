import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it } from 'vitest';
import { mockAuthServer } from '../test/authServer';
import { makeMe, makeStatus } from '../test/fixtures';
import { renderApp } from '../test/render';
import { server } from '../test/server';
import { Drawer, type DrawerSize } from './Dialog';

const KEY = 'magi.drawer.test.width';
const initial = window.innerWidth;

function viewport(width: number) {
  act(() => {
    window.innerWidth = width;
    window.dispatchEvent(new Event('resize'));
  });
}

afterEach(() => viewport(initial));

function open(size?: DrawerSize) {
  const user = userEvent.setup();
  const view = render(
    <Drawer id="test" size={size} open onClose={() => undefined} title="Panel">
      <button type="button">Inside</button>
    </Drawer>,
  );
  return { ...view, user };
}

const panel = () => screen.getByRole('dialog', { name: 'Panel' });
const handle = () => screen.getByRole('separator', { name: 'Resize panel' });

describe('a resizable drawer', () => {
  it('starts wide, by what it holds', () => {
    viewport(1920);
    const view = open();
    expect(panel().style.width).toBe('883px');
    expect(handle()).toHaveAttribute('aria-valuemin', '360');
    expect(handle()).toHaveAttribute('aria-valuemax', '1600');
    expect(handle()).toHaveAttribute('aria-orientation', 'vertical');
    view.unmount();
    open('simple');
    expect(panel().style.width).toBe('560px');
  });

  it('leaves the first focus to the content', () => {
    open();
    expect(screen.getByRole('button', { name: 'Inside' })).toHaveFocus();
  });

  it('is resized by the keyboard within its limits, and remembered', async () => {
    viewport(1920);
    const { user } = open();
    handle().focus();
    await user.keyboard('{ArrowLeft}');
    expect(panel().style.width).toBe('907px');
    expect(handle()).toHaveAttribute('aria-valuenow', '907');
    expect(window.localStorage.getItem(KEY)).toBe('907');
    await user.keyboard('{Shift>}{ArrowRight}{/Shift}');
    expect(panel().style.width).toBe('811px');
    await user.keyboard('{Home}{ArrowRight}');
    expect(panel().style.width).toBe('360px');
    await user.keyboard('{End}{ArrowLeft}');
    expect(panel().style.width).toBe('1600px');
  });

  it('switches between the default and the wide width', async () => {
    viewport(1920);
    const { user } = open();
    handle().focus();
    await user.keyboard('{Enter}');
    expect(panel().style.width).toBe('1536px');
    await user.click(screen.getByRole('button', { name: 'Restore panel size' }));
    expect(panel().style.width).toBe('883px');
    expect(window.localStorage.getItem(KEY)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Expand panel' }));
    expect(panel().style.width).toBe('1536px');
    fireEvent.doubleClick(handle());
    expect(panel().style.width).toBe('883px');
  });

  it('follows a drag and keeps the width where it ends', () => {
    viewport(1920);
    open();
    fireEvent.pointerDown(handle(), { button: 0, clientX: 1000 });
    fireEvent.pointerMove(handle(), { clientX: 900 });
    expect(panel().style.width).toBe('983px');
    expect(window.localStorage.getItem(KEY)).toBeNull();
    fireEvent.pointerUp(handle(), { clientX: 900 });
    expect(window.localStorage.getItem(KEY)).toBe('983');
    expect(document.body).not.toHaveClass('resizing-x');
  });

  it.each([
    ['abc', '883px'],
    ['-40', '883px'],
    ['Infinity', '883px'],
    ['10', '360px'],
    ['99999', '1600px'],
    ['700', '700px'],
  ])('reads the stored width %s', (stored, expected) => {
    viewport(1920);
    window.localStorage.setItem(KEY, stored);
    open();
    expect(panel().style.width).toBe(expected);
  });

  it('is clamped again when the window shrinks', () => {
    viewport(1920);
    window.localStorage.setItem(KEY, '1400');
    open();
    viewport(1200);
    expect(panel().style.width).toBe('880px');
    viewport(1920);
    expect(panel().style.width).toBe('1400px');
  });

  it('has no handle and no width of its own on a narrow screen', () => {
    viewport(800);
    open();
    expect(screen.queryByRole('separator')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Expand panel' })).not.toBeInTheDocument();
    expect(panel().style.width).toBe('');
  });
});

describe('the sidebar', () => {
  it('is resized within its limits, remembered, and not while collapsed', async () => {
    server.use(http.get('/api/v1/status', () => HttpResponse.json(makeStatus())));
    mockAuthServer(makeMe());
    const { user } = renderApp('/resources');
    const separator = await screen.findByRole('separator', { name: 'Resize sidebar' });
    const aside = separator.closest('aside')!;
    expect(aside.style.width).toBe('');
    expect(separator).toHaveAttribute('aria-valuenow', '248');

    separator.focus();
    await user.keyboard('{ArrowRight}');
    expect(aside.style.width).toBe('272px');
    await user.keyboard('{End}{ArrowRight}');
    expect(aside.style.width).toBe('420px');
    await user.keyboard('{Home}{ArrowLeft}');
    expect(aside.style.width).toBe('220px');
    expect(window.localStorage.getItem('magi.sidebar.width')).toBe('220');

    await user.click(screen.getByRole('button', { name: 'Collapse sidebar' }));
    expect(screen.queryByRole('separator', { name: 'Resize sidebar' })).not.toBeInTheDocument();
    expect(aside.style.width).toBe('');
    await user.click(screen.getByRole('button', { name: 'Expand sidebar' }));
    expect(aside.style.width).toBe('220px');
  });
});
