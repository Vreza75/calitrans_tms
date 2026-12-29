"use client";

// LC-01B.2: an inbox action that writes to a load (update from the work
// item, link to it) carries the version of that target load as the operator
// saw it when they selected it. The pin belongs to one target id: choosing
// another load drops it and pins the new load's version once its detail
// arrives, so a version can never be sent for a different load. After a
// refused, stale request the pin moves to the refreshed version only when
// that refresh arrives. After the operator's own successful write the pin
// moves to the revision the server returned for that load (`repinTo`) -
// which may equal the pinned one, e.g. an update that skipped every field
// (LC-01B.2-R2-CLOSURE, R2-P2-03).
import { useCallback, useState } from "react";

import type { EntityId } from "@/lib/api/identifiers";
import { useLoadDetail } from "@/lib/api/useLoads";

type Pin = { id: EntityId; version: string };

export function usePinnedLoadVersion(loadId: EntityId | null) {
  const detailQuery = useLoadDetail(loadId);
  const target = detailQuery.data && loadId !== null && detailQuery.data.id === loadId ? detailQuery.data : null;
  const currentVersion = target?.row_revision ?? null;
  const [pin, setPin] = useState<Pin | null>(null);
  const [awaitingRefresh, setAwaitingRefresh] = useState(false);

  // Adjusting state during render; every branch converges in one pass.
  if (loadId === null || (pin !== null && pin.id !== loadId)) {
    if (pin !== null || awaitingRefresh) {
      setPin(null);
      setAwaitingRefresh(false);
    }
  } else if (pin === null && currentVersion) {
    setPin({ id: loadId, version: currentVersion });
  } else if (pin !== null && awaitingRefresh && currentVersion && currentVersion !== pin.version) {
    setPin({ id: loadId, version: currentVersion });
    setAwaitingRefresh(false);
  }

  const rebaseAfterRefresh = useCallback(() => setAwaitingRefresh(true), []);
  // Only for the load the write was sent for: a response for another target
  // (the operator retyped the id meanwhile) changes nothing.
  const repinTo = useCallback(
    (id: EntityId | null | undefined, next: string | null | undefined) => {
      if (id == null || !next || id !== loadId) return;
      setPin({ id, version: next });
      setAwaitingRefresh(false);
    },
    [loadId],
  );
  const version = pin !== null && pin.id === loadId && !awaitingRefresh ? pin.version : null;

  return {
    version,
    target,
    isLoading: detailQuery.isLoading && loadId !== null,
    notFound: detailQuery.isError && loadId !== null,
    awaitingRefresh,
    rebaseAfterRefresh,
    repinTo,
  };
}
