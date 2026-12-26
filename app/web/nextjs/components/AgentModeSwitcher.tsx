'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { AgentMode, getSession, setAgentMode } from './chatApi';

const MODES: ReadonlyArray<{
  id: AgentMode;
  label: string;
  readOnly: boolean;
  description: string;
}> = [
  { id: 'build', label: 'Build', readOnly: false, description: 'Full access' },
  { id: 'plan', label: 'Plan', readOnly: true, description: 'Read-only planning' },
  {
    id: 'architect',
    label: 'Architect',
    readOnly: true,
    description: 'Read-only design',
  },
];

const DEFAULT_MODE: AgentMode = 'build';

const normalizeMode = (value: unknown, fallback: AgentMode = DEFAULT_MODE): AgentMode =>
  MODES.some((item) => item.id === value) ? (value as AgentMode) : fallback;

export interface AgentModeSwitcherProps {
  session_id: string;
  connectionStatus?: 'connecting' | 'connected' | 'disconnected' | 'error';
  isStreaming?: boolean;
  interruptPending?: boolean;
  onPendingChange?: (pending: boolean) => void;
}

export const AgentModeSwitcher: React.FC<AgentModeSwitcherProps> = ({
  session_id,
  connectionStatus,
  isStreaming = false,
  interruptPending = false,
  onPendingChange,
}) => {
  const [mode, setMode] = useState<AgentMode>(DEFAULT_MODE);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const requestSeq = useRef(0);
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const onPendingChangeRef = useRef(onPendingChange);
  onPendingChangeRef.current = onPendingChange;

  useEffect(() => {
    const seq = ++requestSeq.current;
    let cancelled = false;
    setMode(DEFAULT_MODE);
    setSaving(false);
    setError(null);
    onPendingChangeRef.current?.(false);

    if (!session_id) {
      return () => {
        cancelled = true;
      };
    }

    void getSession(session_id)
      .then((row) => {
        if (cancelled || requestSeq.current !== seq) return;
        setMode(normalizeMode(row?.agent_mode));
      })
      .catch(() => {
        // The server owns the mode; an unreachable API degrades to build.
      });

    return () => {
      cancelled = true;
    };
  }, [session_id]);

  const handleSelect = useCallback(
    (next: AgentMode) => {
      const isDisabled =
        saving || isStreaming || interruptPending || connectionStatus === 'error';
      if (isDisabled || !session_id || next === mode) return;

      const previous = mode;
      const seq = ++requestSeq.current;
      setMode(next);
      setSaving(true);
      setError(null);
      onPendingChangeRef.current?.(true);

      void setAgentMode(session_id, next)
        .then((row) => {
          if (requestSeq.current !== seq) return;
          setMode(normalizeMode(row?.agent_mode, next));
        })
        .catch((exc: unknown) => {
          if (requestSeq.current !== seq) return;
          setMode(previous);
          setError(
            exc instanceof Error ? exc.message : 'Failed to switch agent mode',
          );
        })
        .finally(() => {
          if (requestSeq.current !== seq) return;
          setSaving(false);
          onPendingChangeRef.current?.(false);
        });
    },
    [
      connectionStatus,
      interruptPending,
      isStreaming,
      mode,
      saving,
      session_id,
    ],
  );

  const handleKeyDown = (
    e: React.KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
    e.preventDefault();
    const delta = e.key === 'ArrowRight' ? 1 : -1;
    const nextIndex = (index + delta + MODES.length) % MODES.length;
    buttonRefs.current[nextIndex]?.focus();
  };

  const isDisabled =
    saving || isStreaming || interruptPending || connectionStatus === 'error';
  const active = MODES.find((item) => item.id === mode);

  return (
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <span className="text-xs font-medium text-gray-600">Agent mode</span>
      <div
        role="group"
        aria-label="Agent mode"
        className="inline-flex rounded-lg border border-gray-300 p-0.5"
      >
        {MODES.map((item, index) => (
          <button
            key={item.id}
            ref={(el) => {
              buttonRefs.current[index] = el;
            }}
            type="button"
            title={item.description}
            aria-pressed={mode === item.id}
            disabled={isDisabled}
            onClick={() => handleSelect(item.id)}
            onKeyDown={(e) => handleKeyDown(e, index)}
            className={`rounded-md px-3 py-1 text-xs font-medium transition-colors focus:outline-none focus:ring-2 focus:ring-blue-500 disabled:cursor-not-allowed disabled:opacity-50 ${
              mode === item.id
                ? 'bg-blue-600 text-white'
                : 'text-gray-700 hover:bg-gray-100'
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>
      {active?.readOnly && (
        <span
          data-testid="agent-mode-readonly"
          className="rounded bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-800"
        >
          read-only
        </span>
      )}
      {error && (
        <div role="alert" className="w-full text-xs text-red-600">
          {error}
        </div>
      )}
    </div>
  );
};

export default AgentModeSwitcher;
