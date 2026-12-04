# ACP server (`orya acp`)

OryaAgent can be driven from any **Agent Client Protocol** host (Zed and
others) as an ACP *agent*. The editor launches `orya acp`, speaks
JSON-RPC 2.0 over stdin/stdout using the LSP-compatible
`Content-Length: N\r\n\r\n` framing, and the server bridges each session
to the same LangGraph agent used by the FastAPI `/sessions` API.

## Start

```bash
orya acp --cwd /path/to/workspace
```

`--cwd` is only the fallback for sessions that omit `cwd` (ACP hosts send
their own in `session/new`). **stdout carries protocol frames only** —
diagnostics are written to stderr through the logging system. The command
disables the stdout span exporter (`ORYA_LLM_TRACE_EXPORTER=off`) so debug
traces never corrupt the protocol.

## Supported methods

| Direction | Method | Notes |
|---|---|---|
| host → agent | `initialize` | capabilities: `loadSession`, `promptCapabilities.embed`, `meta` |
| host → agent | `session/new` | `cwd`, `mcpServers`; returns `sessionId` + modes |
| host → agent | `session/load` | resume a checkpointed thread by `sessionId` |
| host → agent | `session/prompt` | text + embedded-resource blocks; returns `stopReason` |
| host → agent | `session/cancel` | notification; stops the turn in ≤ 500 ms |
| agent → host | `session/update` | `agent_message_chunk`, `tool_call`, `tool_call_update`, `plan` |
| agent → host | `session/request_permission` | fail-closed permission gate (write/execute) |

Every write/execute permission request maps onto the existing
`app/core/permissions.py` policy: unknown, cancelled or timed-out answers
resume with `"deny"`. A denied tool is reported as a normal assistant
message, never as a host error banner.

## Zed

Add the agent server to Zed's `settings.json`:

```json
{
  "agent_servers": {
    "orya": {
      "type": "custom",
      "command": "orya",
      "args": ["acp"],
      "env": {}
    }
  }
}
```

Then open the agent panel and start an `orya` thread. Manual check per
the P-30 acceptance criteria: `session/new` → prompt "create
hello.py" → streamed chunks, an `edit` tool call, a permission prompt,
then completion.

Requirements: the `orya` console script must be on the editor's `PATH`
(`uv run orya acp` also works). Configure providers/keys exactly as for
the rest of OryaAgent (`ORYA_*` env or `~/.orya/config.yaml`); the
handshake itself needs no model key.

## Verification without an editor

```bash
echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1,"clientCapabilities":{}}}' | orya acp
```

The first stdout frame is a successful `initialize` response with the
capabilities above. Protocol unit tests cover fragmentation and id
correlation; `tests/e2e/test_acp_session.py` drives a full session with a
scripted model.

## Session semantics

- Each ACP session maps 1:1 to a checkpoint thread; `session/load`
  resumes it.
- Each session gets its own immutable DFC snapshot and its own permission
  policy; the server never mutates global settings.
- Host `mcpServers` from `session/new` are opened in a session-local MCP
  client factory and exposed as `acp__<server>__<tool>` tools; an
  unreachable server degrades silently and is closed with the session.
- When the host advertises `fs` / `terminal` capabilities, the adapter
  routes read/write/terminal callbacks through the host; otherwise it
  falls back to the local tools (with `validate_path()` and the same
  fail-closed permission gate).
- Spans: `acp.session`, `acp.prompt`, `acp.permission`. Metrics:
  `orya_acp_session_total`, `orya_acp_message_chunks_total`,
  `orya_acp_permission_total{decision}` on `/metrics`.
