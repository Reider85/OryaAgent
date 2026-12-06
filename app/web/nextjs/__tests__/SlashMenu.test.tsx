import React from 'react';
import { fireEvent, render, screen } from '@testing-library/react';
import { FALLBACK_COMMANDS, SlashMenu } from '../components/SlashMenu';

describe('P-38 slash menu', () => {
  it('lists all eight commands', () => {
    render(
      <SlashMenu
        query="/"
        activeIndex={0}
        onActiveChange={() => undefined}
        onSelect={() => undefined}
        commands={FALLBACK_COMMANDS}
      />,
    );

    expect(screen.getAllByRole('option')).toHaveLength(8);
    expect(screen.getByText('/review [path|diff]')).toBeInTheDocument();
  });

  it('filters by prefix and selects the usage text', () => {
    const onSelect = jest.fn();
    render(
      <SlashMenu
        query="/rev"
        activeIndex={0}
        onActiveChange={() => undefined}
        onSelect={onSelect}
        commands={FALLBACK_COMMANDS}
      />,
    );

    expect(screen.getAllByRole('option')).toHaveLength(1);
    fireEvent.click(screen.getByRole('option'));
    expect(onSelect).toHaveBeenCalledWith('/review [path|diff] ');
  });

  it('reports the match count for keyboard autocomplete', () => {
    const onCount = jest.fn();
    render(
      <SlashMenu
        query="/compo"
        activeIndex={0}
        onActiveChange={() => undefined}
        onSelect={() => undefined}
        onMatchCountChange={onCount}
        commands={FALLBACK_COMMANDS}
      />,
    );

    expect(onCount).toHaveBeenCalledWith(1);
    expect(screen.getByRole('option')).toHaveAttribute('aria-selected', 'true');
  });
});
