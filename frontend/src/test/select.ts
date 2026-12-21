import { screen, waitFor, within } from '@testing-library/react';
import type { UserEvent } from '@testing-library/user-event';

/** Opens a `Select` and returns its options (the list stays open until Escape). */
export async function openSelect(user: UserEvent, select: HTMLElement): Promise<HTMLElement[]> {
  await user.click(select);
  const list = await screen.findByRole('listbox');
  return within(list).getAllByRole('option');
}

/**
 * Picks an option of the listbox `Select` the way a user does: open it, wait for the option
 * (options may still be loading), click it. `option` is the value (`data-value`) or the text.
 */
export async function chooseOption(user: UserEvent, select: HTMLElement, option: string) {
  await user.click(select);
  const list = await screen.findByRole('listbox');
  let match: HTMLElement | undefined;
  await waitFor(() => {
    const options = within(list).getAllByRole('option');
    match =
      options.find((o) => o.getAttribute('data-value') === option) ??
      options.find((o) => o.textContent === option);
    if (!match) {
      throw new Error(
        `Option "${option}" not found among: ${options.map((o) => o.textContent).join(', ')}`,
      );
    }
  });
  await user.click(match!);
}
