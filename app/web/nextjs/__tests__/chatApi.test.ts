import {
  getSession,
  listSlashCommands,
  resumeTurn,
  setAgentMode,
  streamTurn,
} from '../components/chatApi';

const sseBody = (chunks: string[]): ReadableStream<Uint8Array> => {
  let index = 0;
  return {
    getReader: () => ({
      read: async () => {
        if (index >= chunks.length) {
          return { done: true, value: undefined };
        }
        const value = Buffer.from(chunks[index++], 'utf8');
        return { done: false, value };
      },
      cancel: async () => undefined,
      releaseLock: () => undefined,
    }),
  } as unknown as ReadableStream<Uint8Array>;
};

describe('P-38 chat API', () => {
  beforeEach(() => {
    global.fetch = jest.fn() as jest.Mock;
  });

  it('posts a slash command to the SSE messages endpoint and parses frames', async () => {
    const frames: Array<{ event: string; data: Record<string, unknown> }> = [];
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      status: 200,
      body: sseBody([
        'event: token\r\ndata: {"content":"hi"}\r\n\r\n',
        'event: done\r\ndata: {"status":"ok","reply":"hi"}\r\n\r\n',
      ]),
    });

    await streamTurn(
      'sess-1',
      '/review app/core/graph.py',
      { command: '/review app/core/graph.py', tier: 'small' },
      (frame) => frames.push(frame),
    );

    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toContain('/sessions/sess-1/messages?stream=true');
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body)).toEqual({
      content: '/review app/core/graph.py',
      command: '/review app/core/graph.py',
      tier: 'small',
    });
    expect(frames.map((frame) => frame.event)).toEqual(['token', 'done']);
    expect(frames[0].data.content).toBe('hi');
  });

  it('resumes with the same command and decision', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      status: 200,
      body: sseBody(['event: done\r\ndata: {"status":"ok","reply":"done"}\r\n\r\n']),
    });

    await resumeTurn('sess-1', 'allow', { command: '/component Button' }, () => undefined);

    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toContain('/sessions/sess-1/resume?stream=true');
    expect(JSON.parse(init.body)).toEqual({ decision: 'allow', command: '/component Button' });
  });

  it('lists slash commands for autocomplete', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => [{ name: 'review', usage: '/review [path|diff]', description: 'review', read_only: true }],
    });

    const commands = await listSlashCommands();
    expect(commands).toHaveLength(1);
    expect((global.fetch as jest.Mock).mock.calls[0][0]).toContain('/slash/commands');
  });

  it('reports a failed request', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: false,
      status: 400,
      text: async () => 'bad request',
    });

    await expect(
      streamTurn('sess-1', '/review', {}, () => undefined),
    ).rejects.toThrow('chat request failed (400)');
  });

  it('reads the authoritative agent mode from GET /sessions/{id}', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 'sess-1', agent_mode: 'plan', messages: [] }),
    });

    const row = await getSession('sess-1');

    expect(row.agent_mode).toBe('plan');
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toContain('/sessions/sess-1');
    expect(init).toBeUndefined();
  });

  it('patches only agent_mode on PATCH /sessions/{id}', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ id: 'sess-1', agent_mode: 'architect' }),
    });

    const row = await setAgentMode('sess-1', 'architect');

    expect(row.agent_mode).toBe('architect');
    const [url, init] = (global.fetch as jest.Mock).mock.calls[0];
    expect(url).toContain('/sessions/sess-1');
    expect(init.method).toBe('PATCH');
    expect(JSON.parse(init.body)).toEqual({ agent_mode: 'architect' });
  });

  it('reports a failed agent mode patch', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: false,
      status: 422,
      text: async () => 'invalid mode',
    });

    await expect(setAgentMode('sess-1', 'plan')).rejects.toThrow(
      'agent mode patch failed (422): invalid mode',
    );
  });

  it('forwards auto_approve on both streamTurn and resumeTurn', async () => {
    (global.fetch as jest.Mock).mockResolvedValue({
      ok: true,
      status: 200,
      body: sseBody(['event: done\r\ndata: {"status":"ok","reply":"done"}\r\n\r\n']),
    });

    await streamTurn('sess-1', 'write a file', { auto_approve: true }, () => undefined);
    expect(JSON.parse((global.fetch as jest.Mock).mock.calls[0][1].body)).toEqual({
      content: 'write a file',
      auto_approve: true,
    });

    await resumeTurn('sess-1', 'allow', { auto_approve: true }, () => undefined);
    expect(JSON.parse((global.fetch as jest.Mock).mock.calls[1][1].body)).toEqual({
      decision: 'allow',
      auto_approve: true,
    });
  });
});
