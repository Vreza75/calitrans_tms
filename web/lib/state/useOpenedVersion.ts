"use client";

// LC-01B.2: the state an operator acts on is the state they saw when they
// opened or selected the record - never one swapped in silently by a
// background realtime refresh while their control is open. This hook pins a
// snapshot (version token plus any expected fields: status, driver, truck)
// the first time the record's version is known, and keeps it until
// `rebaseAfterRefresh` is called after a refused, stale request (409). It
// then adopts the next snapshot whose version *differs* - the refreshed
// record now on screen - so a deliberate retry is checked against what the
// operator has seen, and a retry before the refresh lands is still refused.
//
// Version tokens are opaque strings compared for equality only, never
// parsed: a JavaScript Date would drop the microseconds the server compares.
// Mount the owning component per record (React `key`) so a snapshot never
// carries from one load or work item to another.
import { useCallback, useState } from "react";

type Snapshot = { version: string | null };

export function useOpenedSnapshot<T extends Snapshot>(current: T | null | undefined) {
  const [pinned, setPinned] = useState<T | null>(current?.version ? current : null);
  const [awaitingRefresh, setAwaitingRefresh] = useState(false);

  // Adjusting state during render (React's documented pattern for deriving
  // state from props): no effect, no commit that still holds the old value.
  if (pinned === null && current?.version) {
    setPinned(current);
  } else if (awaitingRefresh && current?.version && current.version !== pinned?.version) {
    setPinned(current);
    setAwaitingRefresh(false);
  }

  const rebaseAfterRefresh = useCallback(() => setAwaitingRefresh(true), []);
  const repin = useCallback((next: T | null) => {
    setPinned(next?.version ? next : null);
    setAwaitingRefresh(false);
  }, []);

  return { snapshot: pinned, awaitingRefresh, rebaseAfterRefresh, repin };
}
