import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { Dialog, FilterBar, Select, ShortcutsProvider } from '.';

const OPTIONS = [
  { value: 'a', label: 'Alfa' },
  { value: 'b', label: 'Bravo' },
  { value: 'c', label: 'Charlie', disabled: true },
  { value: 'd', label: 'Delta' },
];

function ControlledSelect({ onValue }: { onValue?: (v: string) => void }) {
  const [value, setValue] = useState('a');
  return (
    <Select
      label="Lettera"
      name="letter"
      options={OPTIONS}
      value={value}
      onChange={(event) => {
        setValue(event.target.value);
        onValue?.(event.target.value);
      }}
    />
  );
}

describe('Select', () => {
  it('is a labelled combobox that shows the chosen option and exposes its value', () => {
    render(<ControlledSelect />);
    const trigger = screen.getByRole('combobox', { name: 'Lettera' });
    expect(trigger).toHaveTextContent('Alfa');
    expect(trigger).toHaveValue('a');
    expect(trigger).toHaveAttribute('aria-haspopup', 'listbox');
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('opens on click, marks the selected option and chooses with a click', async () => {
    const user = userEvent.setup();
    const onValue = vi.fn();
    render(<ControlledSelect onValue={onValue} />);
    const trigger = screen.getByRole('combobox', { name: 'Lettera' });
    await user.click(trigger);
    const options = within(screen.getByRole('listbox')).getAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(['Alfa', 'Bravo', 'Charlie', 'Delta']);
    expect(options[0]).toHaveAttribute('aria-selected', 'true');
    expect(options[2]).toHaveAttribute('aria-disabled', 'true');
    await user.click(options[3]!);
    expect(onValue).toHaveBeenCalledWith('d');
    expect(trigger).toHaveTextContent('Delta');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('works from the keyboard: arrows skip disabled options, Home/End, Enter chooses', async () => {
    const user = userEvent.setup();
    render(<ControlledSelect />);
    const trigger = screen.getByRole('combobox', { name: 'Lettera' });
    trigger.focus();
    await user.keyboard('{ArrowDown}');
    expect(screen.getByRole('listbox')).toBeInTheDocument();
    expect(trigger).toHaveAttribute('aria-activedescendant', expect.stringMatching(/-0$/));
    await user.keyboard('{ArrowDown}{ArrowDown}');
    // Charlie is disabled: the second arrow lands on Delta.
    expect(screen.getByRole('option', { name: 'Delta' }).id).toBe(
      trigger.getAttribute('aria-activedescendant'),
    );
    await user.keyboard('{Home}');
    expect(screen.getByRole('option', { name: 'Alfa' }).id).toBe(
      trigger.getAttribute('aria-activedescendant'),
    );
    await user.keyboard('{End}{Enter}');
    expect(trigger).toHaveValue('d');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('typeahead chooses directly when closed and moves the highlight when open', async () => {
    const user = userEvent.setup();
    const { unmount } = render(<ControlledSelect />);
    screen.getByRole('combobox', { name: 'Lettera' }).focus();
    await user.keyboard('b');
    expect(screen.getByRole('combobox', { name: 'Lettera' })).toHaveValue('b');
    unmount();

    render(<ControlledSelect />);
    const trigger = screen.getByRole('combobox', { name: 'Lettera' });
    trigger.focus();
    await user.keyboard('{ArrowDown}d');
    expect(screen.getByRole('option', { name: 'Delta' }).id).toBe(
      trigger.getAttribute('aria-activedescendant'),
    );
    expect(trigger).toHaveValue('a');
    await user.keyboard('{Enter}');
    expect(trigger).toHaveValue('d');
  });

  it('Escape closes the list and keeps the focus; a click outside closes it too', async () => {
    const user = userEvent.setup();
    render(
      <>
        <ControlledSelect />
        <button>Fuori</button>
      </>,
    );
    const trigger = screen.getByRole('combobox', { name: 'Lettera' });
    await user.click(trigger);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).toBeNull();
    expect(trigger).toHaveFocus();
    await user.click(trigger);
    await user.click(screen.getByRole('button', { name: 'Fuori' }));
    expect(screen.queryByRole('listbox')).toBeNull();
  });

  it('adds the placeholder as an empty option and submits the value with a form', async () => {
    const user = userEvent.setup();
    render(
      <form aria-label="f">
        <Select label="Tipo" name="kind" placeholder="Qualsiasi" options={OPTIONS} />
      </form>,
    );
    const trigger = screen.getByRole('combobox', { name: 'Tipo' });
    expect(trigger).toHaveTextContent('Qualsiasi');
    await user.click(trigger);
    expect(screen.getAllByRole('option')).toHaveLength(5);
    await user.click(screen.getByRole('option', { name: 'Bravo' }));
    const data = new FormData(screen.getByRole('form', { name: 'f' }) as HTMLFormElement);
    expect(data.get('kind')).toBe('b');
  });

  it('inside a Dialog, Escape closes only the list; the next Escape closes the dialog', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <Dialog open onClose={onClose} title="Scelta">
        <ControlledSelect />
      </Dialog>,
    );
    const trigger = screen.getByRole('combobox', { name: 'Lettera' });
    await user.click(trigger);
    await user.click(screen.getByRole('option', { name: 'Bravo' }));
    await user.click(trigger);
    await user.keyboard('{Escape}');
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: 'Scelta' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('shows the error and does not open when disabled', async () => {
    const user = userEvent.setup();
    render(<Select label="Ruolo" options={OPTIONS} error="Scegli un ruolo" disabled />);
    const trigger = screen.getByRole('combobox', { name: 'Ruolo' });
    expect(trigger).toBeDisabled();
    expect(trigger).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByText('Scegli un ruolo')).toBeInTheDocument();
    await user.click(trigger);
    expect(screen.queryByRole('listbox')).toBeNull();
  });
});

describe('FilterBar', () => {
  function Host({ onRemove = () => undefined }: { onRemove?: () => void }) {
    const [search, setSearch] = useState('');
    return (
      <FilterBar
        searchLabel="Cerca"
        search={search}
        onSearchChange={setSearch}
        filters={<Select label="TLP" options={OPTIONS} />}
        active={[{ id: 'tlp', label: 'TLP: AMBER', onRemove }]}
      />
    );
  }

  it('has a search field with a "/" hint and a counted filters button', () => {
    render(<Host />);
    expect(screen.getByRole('searchbox', { name: 'Cerca' })).toBeInTheDocument();
    expect(screen.getByText('/')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Filtri · 1' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });

  it('opens a popover with the filters, closes with Escape and returns focus', async () => {
    const user = userEvent.setup();
    render(<Host />);
    const button = screen.getByRole('button', { name: 'Filtri · 1' });
    await user.click(button);
    const popover = screen.getByRole('dialog', { name: 'Filtri di ricerca' });
    expect(within(popover).getByRole('combobox', { name: 'TLP' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(button).toHaveFocus();
  });

  it('keeps the popover open while a Select inside it is used, closes on an outside click', async () => {
    const user = userEvent.setup();
    render(
      <>
        <Host />
        <button>Fuori</button>
      </>,
    );
    await user.click(screen.getByRole('button', { name: 'Filtri · 1' }));
    await user.click(screen.getByRole('combobox', { name: 'TLP' }));
    await user.click(screen.getByRole('option', { name: 'Bravo' }));
    expect(screen.getByRole('dialog', { name: 'Filtri di ricerca' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Fuori' }));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('shows active filters as chips that can be removed', async () => {
    const user = userEvent.setup();
    const onRemove = vi.fn();
    render(<Host onRemove={onRemove} />);
    const chips = screen.getByRole('list', { name: 'Filtri attivi' });
    expect(within(chips).getByText('TLP: AMBER')).toBeInTheDocument();
    await user.click(within(chips).getByRole('button', { name: 'Rimuovi il filtro TLP: AMBER' }));
    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it('the "/" key focuses the search field when no field has the focus', async () => {
    const user = userEvent.setup();
    render(
      <ShortcutsProvider>
        <Host />
      </ShortcutsProvider>,
    );
    await user.keyboard('/');
    expect(screen.getByRole('searchbox', { name: 'Cerca' })).toHaveFocus();
    // Typing a slash into the field is just text.
    await user.keyboard('a/b');
    expect(screen.getByRole('searchbox')).toHaveValue('a/b');
  });
});
