from __future__ import annotations

import pandas as pd

from db_client import read_df


def find_driver_in_roster(drivers_df: pd.DataFrame | None, driver_name: str) -> dict | None:
    """Case-insensitive lookup of a driver's roster record by name.

    Pure function — takes the roster DataFrame as an argument so it can be
    unit tested without a database. Returns the first matching row as a
    dict, or None if the roster is empty, the name is blank, or no row
    matches.
    """
    name = str(driver_name or "").strip()
    if not name or drivers_df is None or drivers_df.empty:
        return None

    if "driver_name" not in drivers_df.columns:
        return None

    matches = drivers_df[
        drivers_df["driver_name"].astype(str).str.strip().str.casefold() == name.casefold()
    ]
    if matches.empty:
        return None

    return matches.iloc[0].to_dict()


def list_active_drivers() -> pd.DataFrame:
    """Active roster drivers available for Ready to Dispatch assignment,
    ordered by driver name. Phase 10D-2 adds driver_id (additive - existing
    driver_name/phone/truck_number columns unchanged) so callers can
    resolve by id instead of the ambiguous name string (BUSINESS_
    REQUIREMENTS.md D-05) - selected from `drivers` alone, deliberately
    NOT joined to driver_enrollments here: this query runs in every
    environment, including ones the 10D-2 migration hasn't reached yet
    (anything but the disposable QA target as of this phase), and a join
    to a table that may not exist there would break the live Dispatch
    Board dropdown. Enrollment id resolution for a driver that does have
    the new schema belongs in application/enrollments/queries.py, called
    only where the new schema is known to exist."""
    return read_df(
        "select id as driver_id, driver_name, phone, truck_number from drivers "
        "where status = 'Active' and nullif(btrim(truck_number), '') is not null order by driver_name"
    )
