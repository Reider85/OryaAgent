'use client';

import { useEffect, useState } from 'react';
import { ShieldAlert, ShieldCheck } from 'lucide-react';
import {
  AUTO_APPROVE_EVENT,
  readAutoApprove,
  writeAutoApprove,
} from './autoApprove';

export function AutoApproveToggle() {
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    setEnabled(readAutoApprove());
    const sync = () => setEnabled(readAutoApprove());
    window.addEventListener('storage', sync);
    window.addEventListener(AUTO_APPROVE_EVENT, sync);
    return () => {
      window.removeEventListener('storage', sync);
      window.removeEventListener(AUTO_APPROVE_EVENT, sync);
    };
  }, []);

  const toggle = () => {
    const next = !enabled;
    writeAutoApprove(next);
    setEnabled(next);
  };

  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      onClick={toggle}
      title={
        enabled
          ? 'Auto Approve is ON — actions are approved automatically (hard deny rules still apply)'
          : 'Auto Approve is OFF — click to approve all actions by default'
      }
      className={`flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
        enabled
          ? 'border-emerald-500 bg-emerald-50 text-emerald-700'
          : 'border-gray-300 bg-white text-gray-600 hover:bg-gray-50'
      }`}
    >
      {enabled ? (
        <ShieldCheck className="h-4 w-4" />
      ) : (
        <ShieldAlert className="h-4 w-4" />
      )}
      <span>Auto Approve</span>
      <span className="rounded bg-black/5 px-1.5 py-0.5 font-mono text-[10px] font-semibold">
        {enabled ? 'ON' : 'OFF'}
      </span>
    </button>
  );
}
