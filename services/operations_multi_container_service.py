"""Pure planning helper for placeholder movements."""

def pending_container_sequences(container_qty: int, containers_created: int) -> list[int]:
    """Sequence numbers that still need a placeholder container load.

    Pure function, no DB access. Callers must already have validated
    container_qty to a sane range (e.g. 1-10) — this function does not
    reject or clamp an out-of-range value, it just walks it.
    """
    if container_qty <= containers_created:
        return []
    return list(range(containers_created + 1, container_qty + 1))
