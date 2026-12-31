'use client';

export const AUTO_APPROVE_EVENT = 'orya:auto-approve';
const STORAGE_KEY = 'orya_settings';

export function readAutoApprove(): boolean {
  if (typeof window === 'undefined') return false;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return false;
    return Boolean(JSON.parse(raw)?.auto_approve);
  } catch {
    return false;
  }
}

export function writeAutoApprove(enabled: boolean): void {
  if (typeof window === 'undefined') return;
  let current: Record<string, unknown> = {};
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) current = JSON.parse(raw) || {};
  } catch {
    // Corrupt settings — start from a clean object.
  }
  current.auto_approve = Boolean(enabled);
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(current));
  window.dispatchEvent(
    new CustomEvent(AUTO_APPROVE_EVENT, { detail: Boolean(enabled) })
  );
}
