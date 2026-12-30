import { useLayoutEffect } from 'react';

/**
 * A page title takes focus so a route change is announced, but only until the person acts
 * on the new page: a title that mounts late (a page still loading) must not pull focus away
 * from what they have just opened or typed in.
 */
let acted = false;

if (typeof document !== 'undefined') {
  const mark = () => {
    acted = true;
  };
  document.addEventListener('keydown', mark, true);
  document.addEventListener('pointerdown', mark, true);
}

/** Whether a page title may still take focus for the current location. */
export function titleMayTakeFocus(): boolean {
  return !acted;
}

/**
 * Starts a new page: what was pressed to get here does not count. A layout effect, so it
 * runs before the effects of the page mounted in the same commit.
 */
export function usePageStart(locationKey: string): void {
  useLayoutEffect(() => {
    acted = false;
  }, [locationKey]);
}
