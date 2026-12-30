import { screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { mockAuthServer } from '../test/authServer';
import { makeMe } from '../test/fixtures';
import { LANGUAGE_STORAGE_KEY } from '.';
import { en } from './en';
import { it as italian } from './it';

const reload = vi.hoisted(() => vi.fn());
vi.mock('./reload', () => ({ reloadPage: reload }));

/** Every leaf as `key` → its placeholders, sorted. */
function placeholders(node: object, prefix = ''): Record<string, string[]> {
  return Object.entries(node).reduce<Record<string, string[]>>((all, [key, value]) => {
    if (typeof value !== 'string') {
      return { ...all, ...placeholders(value as object, `${prefix}${key}.`) };
    }
    all[prefix + key] = [...value.matchAll(/\{\w+\}/g)].map((match) => match[0]).sort();
    return all;
  }, {});
}

/** The application as a fresh page load would build it: the language is read at import. */
async function loadPage(route: string) {
  vi.resetModules();
  const { renderApp } = await import('../test/render');
  return renderApp(route);
}

describe('dictionaries', () => {
  it('have the same keys and the same placeholders for each key', () => {
    expect(placeholders(italian)).toEqual(placeholders(en));
  });
});

describe('interface language', () => {
  afterEach(() => {
    reload.mockReset();
  });

  it('is English by default', async () => {
    mockAuthServer();
    await loadPage('/login');
    expect(await screen.findByRole('button', { name: en.auth.login.submit })).toBeInTheDocument();
    expect(document.documentElement.lang).toBe('en');
  });

  it('switches to Italian from the account page and keeps it after a reload', async () => {
    mockAuthServer(makeMe());
    const first = await loadPage('/account');
    const select = await screen.findByRole('combobox', { name: en.auth.account.interfaceLanguage });
    await first.user.click(select);
    await first.user.click(screen.getByRole('option', { name: 'Italiano' }));
    expect(window.localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('it');
    expect(reload).toHaveBeenCalledOnce();
    first.unmount();

    await loadPage('/account');
    expect(
      await screen.findByRole('heading', { name: italian.auth.account.title }),
    ).toBeInTheDocument();
    expect(screen.queryByText(en.auth.account.title)).not.toBeInTheDocument();
    expect(document.documentElement.lang).toBe('it');
  });
});
