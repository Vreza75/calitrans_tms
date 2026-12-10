// PostgreSQL BIGINT identifiers in the Web Inbox travel as canonical decimal
// strings (see api/schemas/identifiers.py). A JavaScript number holds
// integers exactly only up to 2^53 - 1: Number("9007199254740995") is
// 9007199254740996, a different record. Never convert these identifiers
// with Number(), parseInt() or unary +; keep and compare them as strings.
// The server validates the range (signed BIGINT) and rejects anything else.

export type EntityId = string;

const DECIMAL_ID = /^-?(0|[1-9][0-9]{0,18})$/;

/** The canonical decimal identifier in `value` (trimmed), or null. */
export function parseEntityId(value: string | null | undefined): EntityId | null {
  const trimmed = (value ?? "").trim();
  return DECIMAL_ID.test(trimmed) ? trimmed : null;
}
