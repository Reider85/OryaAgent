export type Tier = 'small' | 'large' | 'tournament';

export type AgentMode = 'build' | 'plan' | 'architect';

export interface TurnOptions {
  command?: string;
  tier?: Tier;
  auto_approve?: boolean;
}

export interface SessionDetails {
  agent_mode?: AgentMode;
  working_dir?: string | null;
  [key: string]: any;
}

export interface ChatFrame {
  event: string;
  data: Record<string, any>;
}

export interface CommandInfo {
  name: string;
  usage: string;
  description: string;
  read_only: boolean;
}

const apiUrl = (): string =>
  (process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000').replace(/\/$/, '');

const withTurnOptions = (options: TurnOptions): Record<string, any> => ({
  ...(options.command ? { command: options.command } : {}),
  ...(options.tier ? { tier: options.tier } : {}),
  ...(options.auto_approve ? { auto_approve: true } : {}),
});

export async function listSlashCommands(): Promise<CommandInfo[]> {
  const response = await fetch(`${apiUrl()}/slash/commands`);
  if (!response.ok) {
    throw new Error(`slash commands unavailable (${response.status})`);
  }
  return (await response.json()) as CommandInfo[];
}

export async function getSession(sessionId: string): Promise<SessionDetails> {
  const response = await fetch(
    `${apiUrl()}/sessions/${encodeURIComponent(sessionId)}`,
  );
  if (!response.ok) {
    const detail = await response.text().catch(() => '');
    throw new Error(`session unavailable (${response.status}): ${detail}`);
  }
  return (await response.json()) as SessionDetails;
}

export async function setAgentMode(
  sessionId: string,
  mode: AgentMode,
): Promise<SessionDetails> {
  const response = await fetch(
    `${apiUrl()}/sessions/${encodeURIComponent(sessionId)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ agent_mode: mode }),
    },
  );
  if (!response.ok) {
    const detail = await response.text().catch(() => '');
    throw new Error(`agent mode patch failed (${response.status}): ${detail}`);
  }
  return (await response.json()) as SessionDetails;
}

async function consumeSse(
  body: ReadableStream<Uint8Array>,
  onFrame: (frame: ChatFrame) => void,
): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let event = 'message';
  let dataLines: string[] = [];

  const emit = (): void => {
    if (dataLines.length === 0) {
      event = 'message';
      return;
    }
    const raw = dataLines.join('\n');
    dataLines = [];
    const current = event;
    event = 'message';
    try {
      const parsed = JSON.parse(raw);
      onFrame({
        event: current,
        data: parsed && typeof parsed === 'object' ? parsed : { detail: parsed },
      });
    } catch {
      onFrame({ event: current, data: { detail: raw } });
    }
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) {
      break;
    }
    buffer += decoder.decode(value, { stream: true });
    let newline = buffer.indexOf('\n');
    while (newline !== -1) {
      const line = buffer.slice(0, newline).replace(/\r$/, '');
      buffer = buffer.slice(newline + 1);
      if (line === '') {
        emit();
      } else if (!line.startsWith(':')) {
        const colon = line.indexOf(':');
        const field = colon === -1 ? line : line.slice(0, colon);
        let fieldValue = colon === -1 ? '' : line.slice(colon + 1);
        if (fieldValue.startsWith(' ')) {
          fieldValue = fieldValue.slice(1);
        }
        if (field === 'event') {
          event = fieldValue;
        } else if (field === 'data') {
          dataLines.push(fieldValue);
        }
      }
      newline = buffer.indexOf('\n');
    }
  }
  emit();
}

async function postSse(
  path: string,
  payload: Record<string, any>,
  onFrame: (frame: ChatFrame) => void,
): Promise<void> {
  const response = await fetch(`${apiUrl()}${path}?stream=true`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok || !response.body) {
    const detail = await response.text().catch(() => '');
    throw new Error(`chat request failed (${response.status}): ${detail}`);
  }
  await consumeSse(response.body, onFrame);
}

export async function streamTurn(
  sessionId: string,
  content: string,
  options: TurnOptions,
  onFrame: (frame: ChatFrame) => void,
): Promise<void> {
  await postSse(
    `/sessions/${encodeURIComponent(sessionId)}/messages`,
    { content, ...withTurnOptions(options) },
    onFrame,
  );
}

export async function resumeTurn(
  sessionId: string,
  decision: 'allow' | 'deny' | 'always',
  options: TurnOptions,
  onFrame: (frame: ChatFrame) => void,
): Promise<void> {
  await postSse(
    `/sessions/${encodeURIComponent(sessionId)}/resume`,
    { decision, ...withTurnOptions(options) },
    onFrame,
  );
}
