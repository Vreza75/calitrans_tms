// Phase 10D-5D: `<input type="datetime-local">` carries no timezone
// designator - both the browser and JS Date parsing (ECMA-262's Date
// Time String Format) treat that string as the viewer's local
// wall-clock time, never UTC. `driver_assignments.planned_starts_at`/
// `planned_ends_at` are `timestamptz` columns, so what reaches the
// server must be an unambiguous instant (an ISO string with a `Z`/
// offset) - never the bare local string, which a Postgres session
// would otherwise parse in whatever timezone *it* is configured for,
// not the dispatcher's browser timezone. These two pure helpers are
// the only place that conversion happens, so every caller (the
// assignment dialog's form state and its display of an already-
// persisted window) goes through the same logic.

export function localDateTimeInputToIso(value: string): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toISOString();
}

export function isoToLocalDateTimeInputValue(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  );
}
