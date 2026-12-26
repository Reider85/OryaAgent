import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AgentModeSwitcher } from '../AgentModeSwitcher';
import { ChatInterface } from '../ChatInterface';

jest.mock('../WebSocketContext', () => ({
  useWebSocket: () => mockWebSocketState,
}));

const mockWebSocketState = {
  isConnected: true,
  connectionError: null,
  messages: [],
  sendChatMessage: jest.fn(),
  sendStreamRequest: jest.fn(),
  resumeChat: jest.fn(),
  connectionStatus: 'connected' as const,
};

interface Deferred<T> {
  promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

const deferred = <T,>(): Deferred<T> => {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
};

const jsonResponse = (body: unknown, ok = true, status = 200) => ({
  ok,
  status,
  json: async () => body,
  text: async () => (ok ? '' : JSON.stringify(body)),
});

describe('P-43 AgentModeSwitcher', () => {
  beforeEach(() => {
    global.fetch = jest.fn() as jest.Mock;
  });

  it('loads the session mode from GET /sessions/{id} on mount', async () => {
    (global.fetch as jest.Mock).mockResolvedValue(
      jsonResponse({ id: 'sess-1', agent_mode: 'plan' }),
    );

    render(<AgentModeSwitcher session_id="sess-1" />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Plan' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });
    expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
    expect(screen.getByTestId('agent-mode-readonly')).toHaveTextContent(
      'read-only',
    );
    expect((global.fetch as jest.Mock).mock.calls[0][0]).toContain(
      '/sessions/sess-1',
    );
  });

  it('refreshes the switcher when session_id changes and ignores stale GETs', async () => {
    const stale = deferred<ReturnType<typeof jsonResponse>>();
    (global.fetch as jest.Mock)
      .mockImplementationOnce(() => stale.promise)
      .mockResolvedValueOnce(jsonResponse({ agent_mode: 'architect' }));

    const { rerender } = render(<AgentModeSwitcher session_id="sess-1" />);
    rerender(<AgentModeSwitcher session_id="sess-2" />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Architect' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });
    expect(screen.getByTestId('agent-mode-readonly')).toBeInTheDocument();

    stale.resolve(jsonResponse({ agent_mode: 'plan' }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Architect' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });
    expect(screen.getByRole('button', { name: 'Plan' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
  });

  it('optimistically patches Plan and shows the read-only badge', async () => {
    (global.fetch as jest.Mock).mockImplementation((_url: string, init?: RequestInit) =>
      init?.method === 'PATCH'
        ? Promise.resolve(jsonResponse({ agent_mode: 'plan' }))
        : Promise.resolve(jsonResponse({ agent_mode: 'build' })),
    );
    const onPendingChange = jest.fn();

    render(
      <AgentModeSwitcher
        session_id="sess-1"
        onPendingChange={onPendingChange}
      />,
    );
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Plan' }));

    expect(screen.getByRole('button', { name: 'Plan' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByTestId('agent-mode-readonly')).toHaveTextContent(
      'read-only',
    );
    expect(onPendingChange).toHaveBeenCalledWith(true);

    const patchCall = (global.fetch as jest.Mock).mock.calls.find(
      ([, init]) => init?.method === 'PATCH',
    );
    expect(patchCall?.[0]).toContain('/sessions/sess-1');
    expect(JSON.parse(patchCall?.[1].body)).toEqual({ agent_mode: 'plan' });

    await waitFor(() => {
      expect(onPendingChange).toHaveBeenLastCalledWith(false);
    });
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('rolls back the selection and shows an error when PATCH fails', async () => {
    (global.fetch as jest.Mock).mockImplementation((_url: string, init?: RequestInit) =>
      init?.method === 'PATCH'
        ? Promise.resolve(jsonResponse({ detail: 'invalid mode' }, false, 422))
        : Promise.resolve(jsonResponse({ agent_mode: 'build' })),
    );
    const onPendingChange = jest.fn();

    render(
      <AgentModeSwitcher
        session_id="sess-1"
        onPendingChange={onPendingChange}
      />,
    );
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Plan' }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'agent mode patch failed (422)',
      );
    });
    expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByRole('button', { name: 'Plan' })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
    expect(screen.queryByTestId('agent-mode-readonly')).not.toBeInTheDocument();
    expect(onPendingChange).toHaveBeenLastCalledWith(false);
  });

  it.each([
    ['active stream', { isStreaming: true }],
    ['error connection', { connectionStatus: 'error' as const }],
    ['pending interrupt', { interruptPending: true }],
  ])('blocks switching during %s', async (_label, props) => {
    (global.fetch as jest.Mock).mockResolvedValue(
      jsonResponse({ agent_mode: 'build' }),
    );

    render(<AgentModeSwitcher session_id="sess-1" {...props} />);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });

    const plan = screen.getByRole('button', { name: 'Plan' });
    expect(plan).toBeDisabled();
    fireEvent.click(plan);
    expect(
      (global.fetch as jest.Mock).mock.calls.filter(
        ([, init]) => init?.method === 'PATCH',
      ),
    ).toHaveLength(0);
  });

  it('keeps the composer pending until the PATCH settles', async () => {
    const patch = deferred<ReturnType<typeof jsonResponse>>();
    (global.fetch as jest.Mock).mockImplementation((_url: string, init?: RequestInit) =>
      init?.method === 'PATCH'
        ? patch.promise
        : Promise.resolve(jsonResponse({ agent_mode: 'build' })),
    );
    const onPendingChange = jest.fn();

    render(
      <AgentModeSwitcher
        session_id="sess-1"
        onPendingChange={onPendingChange}
      />,
    );
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Architect' }));
    expect(onPendingChange).toHaveBeenLastCalledWith(true);
    expect(screen.getByRole('button', { name: 'Build' })).toBeDisabled();

    patch.resolve(jsonResponse({ agent_mode: 'architect' }));
    await waitFor(() => {
      expect(onPendingChange).toHaveBeenLastCalledWith(false);
    });
    expect(screen.getByRole('button', { name: 'Architect' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
  });

  it('supports keyboard activation and arrow navigation', async () => {
    (global.fetch as jest.Mock).mockImplementation((_url: string, init?: RequestInit) =>
      init?.method === 'PATCH'
        ? Promise.resolve(jsonResponse({ agent_mode: 'plan' }))
        : Promise.resolve(jsonResponse({ agent_mode: 'build' })),
    );

    render(<AgentModeSwitcher session_id="sess-1" />);
    const group = screen.getByRole('group', { name: 'Agent mode' });
    expect(group).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });

    const build = screen.getByRole('button', { name: 'Build' });
    build.focus();
    fireEvent.keyDown(build, { key: 'ArrowRight' });
    expect(screen.getByRole('button', { name: 'Plan' })).toHaveFocus();

    await act(async () => {
      await userEvent.keyboard('{Enter}');
    });
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Plan' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });
  });
});

describe('P-43 ChatInterface composer integration', () => {
  beforeEach(() => {
    global.fetch = jest.fn() as jest.Mock;
    Element.prototype.scrollIntoView = jest.fn();
    mockWebSocketState.sendChatMessage.mockClear();
    mockWebSocketState.sendStreamRequest.mockClear();
  });

  it('loads the mode on mount and blocks the composer until the PATCH settles', async () => {
    const patch = deferred<ReturnType<typeof jsonResponse>>();
    (global.fetch as jest.Mock).mockImplementation(
      (_url: string, init?: RequestInit) =>
        init?.method === 'PATCH'
          ? patch.promise
          : Promise.resolve(jsonResponse({ agent_mode: 'build' })),
    );

    render(<ChatInterface session_id="sess-1" />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Build' })).toHaveAttribute(
        'aria-pressed',
        'true',
      );
    });
    expect((global.fetch as jest.Mock).mock.calls[0][0]).toContain(
      '/sessions/sess-1',
    );

    const textarea = screen.getByPlaceholderText(/Type your message/);
    fireEvent.change(textarea, { target: { value: 'hello' } });
    fireEvent.click(screen.getByRole('button', { name: 'Plan' }));

    expect(textarea).toBeDisabled();
    expect(screen.getByRole('button', { name: /Send/ })).toBeDisabled();
    expect(mockWebSocketState.sendChatMessage).not.toHaveBeenCalled();

    patch.resolve(jsonResponse({ agent_mode: 'plan' }));
    await waitFor(() => {
      expect(textarea).not.toBeDisabled();
    });
    expect(screen.getByTestId('agent-mode-readonly')).toBeInTheDocument();
  });
});
