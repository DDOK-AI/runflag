"""Validate explicit job metadata without importing framework dependencies."""

import re


def _identifier(value):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 128
        and value.strip() == value
        and not re.search(r"[\x00-\x1f\x7f]", value)
    )


def _item_id(value):
    if type(value) is int and abs(value) < 2**53:
        return str(value)
    return value if _identifier(value) else None


def _positive(value):
    return type(value) is int and 0 < value < 2**31


def _batch_fields(metadata):
    # Ignore malformed metadata rather than disrupting a user's callback.
    batch = metadata.get("batch_id")
    if not _identifier(batch):
        return {}
    fields = {"runflag.batch.id": batch}
    item = _item_id(metadata.get("batch_item_id"))
    if item is not None:
        fields["runflag.batch.item_id"] = item
    for key in ("size", "attempt"):
        if _positive(value := metadata.get("batch_" + key)):
            fields["runflag.batch." + key] = value
    return fields
