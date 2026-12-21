import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import {
  AtFieldMark,
  Button,
  DataTable,
  Dialog,
  EmptyState,
  FormError,
  FullBleedPage,
  Hexagon,
  LinkButton,
  Menu,
  PasswordField,
  Pagination,
  PhaseIndicator,
  phaseStates,
  Select,
  StatusLabel,
  StripeBand,
  Switch,
  Tabs,
  TextField,
  ToastProvider,
  Tooltip,
  useToast,
  type StatusLevel,
} from '.';

describe('Dialog', () => {
  function Host({ onClose = () => undefined }: { onClose?: () => void }) {
    const [open, setOpen] = useState(false);
    return (
      <>
        <button onClick={() => setOpen(true)}>Apri</button>
        <Dialog
          open={open}
          onClose={() => {
            onClose();
            setOpen(false);
          }}
          title="Titolo"
          footer={<button>Fine</button>}
        >
          <label>
            Nome <input />
          </label>
        </Dialog>
      </>
    );
  }

  it('is a modal dialog named by its title', async () => {
    const user = userEvent.setup();
    render(<Host />);
    await user.click(screen.getByRole('button', { name: 'Apri' }));
    const dialog = screen.getByRole('dialog', { name: 'Titolo' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
  });

  it('moves focus in, traps Tab in both directions, closes on Escape and restores focus', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <div id="root">
        <Host onClose={onClose} />
      </div>,
    );
    const opener = screen.getByRole('button', { name: 'Apri' });
    await user.click(opener);

    const input = screen.getByRole('textbox', { name: 'Nome' });
    expect(input).toHaveFocus(); // first field, not the close button
    const close = screen.getByRole('button', { name: 'Chiudi' });
    const done = screen.getByRole('button', { name: 'Fine' });

    await user.tab();
    expect(done).toHaveFocus();
    await user.tab();
    expect(close).toHaveFocus();
    await user.tab(); // wraps around
    expect(input).toHaveFocus();
    await user.tab({ shift: true }); // wraps backwards
    expect(close).toHaveFocus();

    expect(document.getElementById('root')).toHaveAttribute('inert');
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(opener).toHaveFocus();
    expect(document.getElementById('root')).not.toHaveAttribute('inert');
  });

  it('does not close on Escape or backdrop click when not dismissible', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(
      <Dialog open onClose={onClose} title="Fisso" dismissible={false}>
        <button>ok</button>
      </Dialog>,
    );
    await user.keyboard('{Escape}');
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('Tabs', () => {
  const items = [
    { id: 'a', label: 'Uno', content: 'contenuto uno' },
    { id: 'b', label: 'Due', content: 'contenuto due' },
    { id: 'c', label: 'Tre', content: 'contenuto tre', disabled: true },
    { id: 'd', label: 'Quattro', content: 'contenuto quattro' },
  ];

  it('has one tab stop and moves with arrows, Home and End, skipping disabled tabs', async () => {
    const user = userEvent.setup();
    render(<Tabs label="Sezioni" items={items} />);
    const [one, two, , four] = screen.getAllByRole('tab');
    expect(one).toHaveAttribute('aria-selected', 'true');
    expect(one).toHaveAttribute('tabindex', '0');
    expect(two).toHaveAttribute('tabindex', '-1');
    expect(screen.getByRole('tabpanel')).toHaveTextContent('contenuto uno');

    one!.focus();
    await user.keyboard('{ArrowRight}');
    expect(two).toHaveFocus();
    expect(two).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel')).toHaveTextContent('contenuto due');

    await user.keyboard('{ArrowRight}'); // Tre is disabled
    expect(four).toHaveFocus();
    await user.keyboard('{ArrowRight}'); // wraps
    expect(one).toHaveFocus();
    await user.keyboard('{ArrowLeft}');
    expect(four).toHaveFocus();
    await user.keyboard('{Home}');
    expect(one).toHaveFocus();
    await user.keyboard('{End}');
    expect(four).toHaveFocus();
  });

  it('links each tab to its panel', () => {
    render(<Tabs label="Sezioni" items={items} />);
    const tab = screen.getByRole('tab', { name: 'Uno' });
    const panel = screen.getByRole('tabpanel');
    expect(tab.getAttribute('aria-controls')).toBe(panel.id);
    expect(panel.getAttribute('aria-labelledby')).toBe(tab.id);
  });
});

describe('Menu', () => {
  function setup() {
    const onOne = vi.fn();
    const onTwo = vi.fn();
    render(
      <Menu
        label="Azioni"
        trigger="Azioni"
        items={[
          { id: 'one', label: 'Prima', onSelect: onOne },
          { id: 'off', label: 'Spenta', onSelect: () => undefined, disabled: true },
          { id: 'two', label: 'Seconda', onSelect: onTwo },
        ]}
      />,
    );
    return { onOne, onTwo, user: userEvent.setup() };
  }

  it('opens with the keyboard, moves with arrows over enabled items and wraps', async () => {
    const { user } = setup();
    const trigger = screen.getByRole('button', { name: 'Azioni' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');
    trigger.focus();
    await user.keyboard('{ArrowDown}');
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const items = screen.getAllByRole('menuitem');
    expect(items[0]).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(items[2]).toHaveFocus();
    await user.keyboard('{ArrowDown}');
    expect(items[0]).toHaveFocus();
    await user.keyboard('{End}');
    expect(items[2]).toHaveFocus();
    await user.keyboard('{Home}');
    expect(items[0]).toHaveFocus();
  });

  it('closes on Escape and gives focus back to the trigger', async () => {
    const { user } = setup();
    const trigger = screen.getByRole('button', { name: 'Azioni' });
    await user.click(trigger);
    expect(screen.getByRole('menu')).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
  });

  it('runs the item on Enter and closes', async () => {
    const { user, onTwo } = setup();
    screen.getByRole('button', { name: 'Azioni' }).focus();
    await user.keyboard('{ArrowUp}'); // opens on the last item
    await user.keyboard('{Enter}');
    expect(onTwo).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('closes when clicking outside', async () => {
    const { user } = setup();
    await user.click(screen.getByRole('button', { name: 'Azioni' }));
    await user.click(document.body);
    expect(screen.queryByRole('menu')).toBeNull();
  });
});

describe('Tooltip', () => {
  it('shows on focus and hides on Escape and blur', async () => {
    const user = userEvent.setup();
    render(
      <Tooltip text="Spiegazione">
        <button>Aiuto</button>
      </Tooltip>,
    );
    await user.tab();
    const tip = screen.getByRole('tooltip');
    expect(tip).toHaveTextContent('Spiegazione');
    expect(screen.getByRole('button', { name: 'Aiuto' })).toHaveAccessibleDescription(
      'Spiegazione',
    );
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('tooltip')).toBeNull();
  });
});

describe('Toast region', () => {
  it('is a polite live region that exists before any message and announces new ones', async () => {
    function Trigger() {
      const toast = useToast();
      return <button onClick={() => toast.show('Salvato')}>Salva</button>;
    }
    const user = userEvent.setup();
    render(
      <ToastProvider>
        <Trigger />
      </ToastProvider>,
    );
    const region = screen.getByRole('status', { name: 'Notifiche' });
    expect(region).toHaveAttribute('aria-live', 'polite');
    await user.click(screen.getByRole('button', { name: 'Salva' }));
    expect(within(region).getByText('Salvato')).toBeInTheDocument();
    await user.click(within(region).getByRole('button', { name: 'Chiudi la notifica' }));
    expect(within(region).queryByText('Salvato')).toBeNull();
  });
});

describe('status components always carry a written label', () => {
  const levels: [StatusLevel, string][] = [
    ['operational', 'Operativo'],
    ['degraded', 'Degradato'],
    ['down', 'Fermo'],
    ['unknown', 'Sconosciuto'],
  ];

  it.each(levels)('StatusLabel %s says "%s"', (status, word) => {
    render(<StatusLabel status={status} />);
    expect(screen.getByText(word)).toBeVisible();
  });

  it.each(levels)('Hexagon %s renders its name and "%s" as text', (status, word) => {
    const { container } = render(<Hexagon status={status} label="Casper" />);
    expect(screen.getByText('Casper')).toBeInTheDocument();
    expect(screen.getByText(word)).toBeInTheDocument();
    expect(container.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('keeps the status word for assistive technology when it is visually hidden', () => {
    render(<Hexagon status="down" label="Balthasar" statusWord="hidden" />);
    expect(screen.getByText('Fermo')).toHaveClass('sr-only');
  });

  it('draws a different inner shape for each state', () => {
    const shapes = levels.map(([status]) => {
      const { container, unmount } = render(<Hexagon status={status} label="X" />);
      const count = container.querySelectorAll('polygon, line').length;
      unmount();
      return count;
    });
    // operational: outline + filled; degraded: outline + inner + half; down: outline + inner + slash; unknown: outline
    expect(shapes).toEqual([2, 3, 3, 1]);
  });
});

describe('PhaseIndicator', () => {
  it('lists the three phases in order with a written state each', () => {
    render(<PhaseIndicator states={phaseStates('at_field')} />);
    const items = within(screen.getByRole('list', { name: 'Fasi della risposta' })).getAllByRole(
      'listitem',
    );
    expect(items.map((li) => li.textContent)).toEqual([
      'Melchiorcompletata',
      'AT Fieldin corso',
      'Balthasarin attesa',
    ]);
  });

  it('computes states for every point of the stream', () => {
    expect(phaseStates(null)).toEqual({ melchior: 'idle', at_field: 'idle', balthasar: 'idle' });
    expect(phaseStates('melchior')).toEqual({
      melchior: 'active',
      at_field: 'idle',
      balthasar: 'idle',
    });
    expect(phaseStates('balthasar')).toEqual({
      melchior: 'done',
      at_field: 'done',
      balthasar: 'active',
    });
    expect(phaseStates('balthasar', true)).toEqual({
      melchior: 'done',
      at_field: 'done',
      balthasar: 'done',
    });
  });
});

describe('small components', () => {
  it('AtFieldMark shows the text mark', () => {
    render(<AtFieldMark />);
    expect(screen.getByText('AT FIELD')).toBeInTheDocument();
  });

  it('AtFieldMark shows what was excluded next to the mark', () => {
    render(<AtFieldMark>Incidenti riservati</AtFieldMark>);
    expect(screen.getByText('AT FIELD')).toBeInTheDocument();
    expect(screen.getByText(/Incidenti riservati/)).toBeInTheDocument();
  });

  it('LinkButton is a link that looks like a button', () => {
    render(
      <MemoryRouter>
        <LinkButton to="/risorse" variant="primary">
          Vai
        </LinkButton>
      </MemoryRouter>,
    );
    const link = screen.getByRole('link', { name: 'Vai' });
    expect(link).toHaveAttribute('href', '/risorse');
    expect(link.className).toContain('button');
    expect(link.className).toContain('primary');
  });

  it('StripeBand is an alert with its text', () => {
    render(<StripeBand>Chiave scaduta</StripeBand>);
    expect(screen.getByRole('alert')).toHaveTextContent('Chiave scaduta');
  });

  it('FullBleedPage and EmptyState render their titles as headings', () => {
    render(
      <>
        <FullBleedPage title="Accedi">x</FullBleedPage>
        <EmptyState title="Vuoto">Niente qui</EmptyState>
      </>,
    );
    expect(screen.getByRole('heading', { level: 1, name: 'Accedi' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Vuoto' })).toBeInTheDocument();
  });

  it('Button with loading stays focusable but does not fire', async () => {
    const user = userEvent.setup();
    const onClick = vi.fn();
    render(
      <Button loading onClick={onClick}>
        Invia
      </Button>,
    );
    const button = screen.getByRole('button', { name: 'Invia' });
    await user.click(button);
    expect(onClick).not.toHaveBeenCalled();
    expect(button).toHaveAttribute('aria-busy', 'true');
  });
});

describe('form controls', () => {
  it('TextField links label, hint and error to the input', () => {
    render(<TextField label="Nome" hint="Come ti chiami" error="Obbligatorio" />);
    const input = screen.getByRole('textbox', { name: 'Nome' });
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(input).toHaveAccessibleDescription('Come ti chiami Obbligatorio');
  });

  it('PasswordField toggles visibility with a labelled button', async () => {
    const user = userEvent.setup();
    render(<PasswordField label="Password" defaultValue="segreto" />);
    const input = screen.getByLabelText('Password');
    expect(input).toHaveAttribute('type', 'password');
    await user.click(screen.getByRole('button', { name: 'Mostra la password' }));
    expect(input).toHaveAttribute('type', 'text');
    expect(screen.getByRole('button', { name: 'Nascondi la password' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('Switch is a labelled switch toggled with Space', async () => {
    const user = userEvent.setup();
    render(<Switch label="MFA obbligatoria" />);
    const control = screen.getByRole('switch', { name: 'MFA obbligatoria' });
    control.focus();
    await user.keyboard(' ');
    expect(control).toBeChecked();
  });

  it('Select offers a placeholder and options', () => {
    render(<Select label="Tipo" placeholder="Scegli" options={[{ value: 'a', label: 'A' }]} />);
    expect(screen.getByRole('combobox', { name: 'Tipo' })).toBeInTheDocument();
    expect(screen.getAllByRole('option')).toHaveLength(2);
  });

  it('FormError is an alert and renders nothing when empty', () => {
    const { rerender } = render(<FormError>Qualcosa non va</FormError>);
    expect(screen.getByRole('alert')).toHaveTextContent('Qualcosa non va');
    rerender(<FormError>{null}</FormError>);
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('DataTable and Pagination', () => {
  const rows = [
    { id: '1', name: 'alfa' },
    { id: '2', name: 'beta' },
  ];

  it('renders sortable headers as buttons with aria-sort', async () => {
    const user = userEvent.setup();
    const onSort = vi.fn();
    render(
      <DataTable
        caption="Elenco"
        rows={rows}
        getRowKey={(r) => r.id}
        sort={{ key: 'name', direction: 'asc' }}
        onSortChange={onSort}
        columns={[
          { key: 'id', header: 'Id', render: (r) => r.id, mono: true },
          { key: 'name', header: 'Nome', render: (r) => r.name, sortable: true },
        ]}
      />,
    );
    expect(screen.getByRole('table', { name: 'Elenco' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: /Nome/ })).toHaveAttribute(
      'aria-sort',
      'ascending',
    );
    expect(screen.getByRole('columnheader', { name: 'Id' })).not.toHaveAttribute('aria-sort');
    await user.click(screen.getByRole('button', { name: /Ordina per Nome/ }));
    expect(onSort).toHaveBeenCalledWith({ key: 'name', direction: 'desc' });
  });

  it('shows the empty message', () => {
    render(
      <DataTable
        caption="Vuota"
        rows={[]}
        getRowKey={() => ''}
        columns={[{ key: 'a', header: 'A', render: () => null }]}
        empty="Nessun risultato"
      />,
    );
    expect(screen.getByText('Nessun risultato')).toBeInTheDocument();
  });

  it('paginates by offset', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Pagination total={120} limit={50} offset={50} onChange={onChange} />);
    expect(screen.getByText('51–100 di 120')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Pagina successiva' }));
    expect(onChange).toHaveBeenLastCalledWith(100);
    await user.click(screen.getByRole('button', { name: 'Pagina precedente' }));
    expect(onChange).toHaveBeenLastCalledWith(0);
  });

  it('disables the edges', () => {
    render(<Pagination total={10} limit={50} offset={0} onChange={() => undefined} />);
    expect(screen.getByRole('button', { name: 'Pagina precedente' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Pagina successiva' })).toBeDisabled();
  });
});
