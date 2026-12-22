import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { buildBoard } from './board';
import { DeliberationBoard } from './DeliberationBoard';
import { detailedStatus } from './testing';

describe('Stato board strip', () => {
  it('keeps the checks of highest priority when they do not all fit', () => {
    const providers = Array.from({ length: 9 }, (_, i) => ({
      id: `p${i}`,
      display_name: `Prov ${i}`,
      kind: 'local',
      configured: true,
      status: i === 8 ? 'down' : 'ok',
      detail: '',
      checked_at: null,
    }));
    const data = detailedStatus({ balthasar: { details: { providers } } });
    const model = buildBoard({ data, query: 'success' });
    render(<DeliberationBoard model={model} />);
    // The failing provider is last in the list and first in importance.
    expect(screen.getByText(/^\d\d Prov 8$/)).toBeInTheDocument();
    expect(screen.queryByText(/^\d\d Prov 7$/)).toBeNull();
  });
});
