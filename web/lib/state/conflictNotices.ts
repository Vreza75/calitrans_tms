"use client";

// LC-01B.2: a refused, stale request (409) leaves an explanation that must
// survive the refresh it triggers - the refetch can re-render, move or
// remount the component that showed it (a Dispatch Board card changes
// column when someone else changed its status) and a page reload must not
// silently drop it. Notices are kept per record in this tab's
// sessionStorage, keyed by scope and exact entity id, so one load's or work
// item's explanation never shows on another. Cleared when the operator
// dismisses it or completes an action on that record.
import { useCallback, useSyncExternalStore } from "react";

const STORAGE_KEY = "calitrans.conflictNotices.v1";
const EMPTY: Record<string, string> = {};

type Listener = () => void;
const listeners = new Set<Listener>();
let cache: Record<string, string> | null = null;

function storage(): Storage | null {
  try {
    return typeof window === "undefined" ? null : window.sessionStorage;
  } catch {
    return null;
  }
}

function read(): Record<string, string> {
  if (cache) return cache;
  try {
    const raw = storage()?.getItem(STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    cache = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, string>) : {};
  } catch {
    cache = {};
  }
  return cache;
}

function write(next: Record<string, string>) {
  cache = next;
  try {
    storage()?.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    // Storage may be unavailable (private mode); the in-memory copy still
    // carries the notice across re-renders and remounts in this tab.
  }
  listeners.forEach((listener) => listener());
}

export function conflictKey(scope: string, id: string): string {
  return `${scope}:${id}`;
}

export function setConflictNotice(key: string, message: string) {
  write({ ...read(), [key]: message });
}

export function clearConflictNotice(key: string) {
  const current = read();
  if (!(key in current)) return;
  const next = { ...current };
  delete next[key];
  write(next);
}

/** Test-only: forget every notice and the in-memory cache. */
export function resetConflictNoticesForTests() {
  cache = null;
  try {
    storage()?.removeItem(STORAGE_KEY);
  } catch {
    // ignore
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: Listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useConflictNotice(key: string) {
  const message = useSyncExternalStore(
    subscribe,
    () => read()[key] ?? null,
    () => EMPTY[key] ?? null,
  );
  const set = useCallback((text: string) => setConflictNotice(key, text), [key]);
  const clear = useCallback(() => clearConflictNotice(key), [key]);
  return { message, set, clear };
}
