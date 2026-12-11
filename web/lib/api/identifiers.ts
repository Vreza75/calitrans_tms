// PostgreSQL BIGINT identifiers in the Web Inbox travel as canonical decimal
// strings (see api/schemas/identifiers.py). A JavaScript number holds
// integers exactly only up to 2^53 - 1: Number("9007199254740995") is
// 9007199254740996, a different record. Never convert these identifiers
// with Number(), parseInt() or unary +; keep and compare them as strings.
// One canonical spelling per identifier: the same string the server emits
// (Python str(int)), so URL state, query keys and realtime invalidation all
// name the same cache entry. The server rejects anything non-canonical.

export type EntityId = string;

const DECIMAL_ID = /^-?(0|[1-9][0-9]{0,18})$/;
// BigInt comparison is exact (never a JavaScript number).
const BIGINT_MIN = BigInt("-9223372036854775808");
const BIGINT_MAX = BigInt("9223372036854775807");

/** The canonical decimal identifier in `value`, or null.
 *  Surrounding whitespace is trimmed and "-0" (e.g. typed into the URL)
 *  canonicalizes to "0"; anything else non-canonical or outside the signed
 *  BIGINT range is null. */
export function parseEntityId(value: string | null | undefined): EntityId | null {
  const trimmed = (value ?? "").trim();
  if (!DECIMAL_ID.test(trimmed)) return null;
  if (trimmed === "-0") return "0";
  const exact = BigInt(trimmed);
  return exact < BIGINT_MIN || exact > BIGINT_MAX ? null : trimmed;
}
