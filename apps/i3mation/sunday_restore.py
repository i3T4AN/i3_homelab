"""Read-only verification of the scheduled Sunday generation's retained catalog."""
import re

import lab_blocks


def sample(day, *, drill=None, magnet_hash=None):
    """Return (pass/fail/unpublished, safe detail) without persisting or notifying."""
    call = lab_blocks.backup if drill is None else drill
    params = {"day": day, "source": "media"}
    if magnet_hash is not None:
        if not isinstance(magnet_hash, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", magnet_hash):
            return False, "Magnet restore drill needs a valid expected record hash."
        params["magnet_hash"] = magnet_hash
    try:
        data = call("weekly_drill", params, timeout=28)
    except Exception:
        return False, "Magnet catalog restore drill could not read the Sunday backup."
    if isinstance(data, dict) and data.get("day") == day:
        if data.get("status") == "unpublished":
            return None, "Magnet restore drill skipped: that Sunday's full generation is not published."
        if data.get("status") == "incomplete":
            return False, "Magnet restore drill skipped: that Sunday's full generation is incomplete."
        if (data.get("status") == "checked" and data.get("source") == "media"
                and isinstance(data.get("snapshot"), str) and re.fullmatch(r"[a-f0-9]{12}", data["snapshot"])
                and type(data.get("bytes")) is int and 0 < data["bytes"] <= 8 * 1024 * 1024
                and data.get("schema_ok") is True and data.get("integrity_ok") is True):
            if magnet_hash is not None:
                if data.get("sample_present") is True and data.get("matches_expectation") is True:
                    return True, "Magnet catalog restored in isolation; SQLite integrity, schema and expected record passed."
                return False, "Magnet catalog restored and SQLite passed, but the expected record was not verified."
            if "sample_present" in data and data["sample_present"] is None and data.get("matches_expectation") is True:
                return True, "Magnet catalog restored in isolation; SQLite integrity and schema passed."
    return False, "Magnet catalog restore drill did not verify SQLite integrity and schema."
