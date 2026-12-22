import { render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { mockAuthServer } from '../test/authServer';
import { makeMe } from '../test/fixtures';
import { renderApp } from '../test/render';
import { AtFieldEmblem } from './AtFieldEmblem';
import { Card } from './Card';
import { PhaseIndicator, phaseStates } from './PhaseIndicator';
import { SegmentedProgress } from './SegmentedProgress';

const rings = (container: HTMLElement) => container.querySelectorAll('[data-ring]');

describe('AtFieldEmblem', () => {
  it('draws one octagon band per excluded entry, capped at eight', () => {
    expect(rings(render(<AtFieldEmblem rings={2} size={48} />).container)).toHaveLength(2);
    expect(rings(render(<AtFieldEmblem rings={20} size={96} />).container)).toHaveLength(8);
    expect(rings(render(<AtFieldEmblem rings={8} size={16} />).container)).toHaveLength(3);
  });

  it('is an image with a name, or decorative beside a caption', () => {
    const named = render(<AtFieldEmblem title="Due collezioni escluse" />);
    expect(screen.getByRole('img', { name: 'Due collezioni escluse' })).toBeInTheDocument();
    named.unmount();
    const { container } = render(<AtFieldEmblem state="blocked" />);
    expect(screen.queryByRole('img')).toBeNull();
    expect(container.querySelector('svg')).toHaveAttribute('data-state', 'blocked');
  });
});

describe('PhaseIndicator figures', () => {
  it('shows the real figures, the elapsed time and how a stopped answer ended', () => {
    render(
      <PhaseIndicator
        states={phaseStates('at_field')}
        figures={{ at_field: '1 esclusa' }}
        excluded={1}
        outcome="error"
        elapsed="4 s"
      />,
    );
    const [, atField] = screen.getAllByRole('listitem');
    expect(atField).toHaveTextContent('AT Fielderrore1 esclusa');
    expect(atField).toHaveAttribute('data-state', 'error');
    expect(atField?.querySelectorAll('[data-ring]')).toHaveLength(1);
    expect(screen.getByText('4 s')).toBeInTheDocument();
  });
});

describe('SegmentedProgress', () => {
  it('lists the real steps with a written state and marks the current one', () => {
    render(
      <SegmentedProgress
        label="Importazione"
        steps={[
          { id: 'a', label: 'Caricamento', state: 'done' },
          { id: 'b', label: 'Indicizzazione', state: 'active' },
        ]}
      />,
    );
    const items = within(screen.getByRole('list', { name: 'Importazione' })).getAllByRole(
      'listitem',
    );
    expect(items.map((li) => li.textContent)).toEqual([
      'Caricamentocompletata',
      'Indicizzazionein corso',
    ]);
    expect(items[1]).toHaveAttribute('aria-current', 'step');
  });
});

describe('Card header strip', () => {
  it('numbers the strip without changing the heading name', () => {
    render(
      <Card title="Provider" index={1} level="signal">
        x
      </Card>,
    );
    expect(screen.getByRole('heading', { name: 'Provider' })).toBeInTheDocument();
    expect(screen.getByText('01 ──')).toHaveAttribute('aria-hidden', 'true');
  });
});

describe('boot sequence', () => {
  it('shows once after the session check, then never again while moving around', async () => {
    mockAuthServer(makeMe({ permissions: ['sessions.use'] }));
    const { router } = renderApp('/account', { boot: true });
    const boot = await screen.findByTestId('boot');
    expect(within(boot).getByText('Casper')).toBeInTheDocument();
    expect(within(boot).getByText('Melchior')).toBeInTheDocument();
    expect(within(boot).getByText('Balthasar')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId('boot')).toBeNull(), { timeout: 3000 });
    await router.navigate('/sessioni');
    expect(screen.queryByTestId('boot')).toBeNull();
  });
});
