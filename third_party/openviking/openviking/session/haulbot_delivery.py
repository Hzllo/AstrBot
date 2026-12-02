# Copyright (c) 2026 HAULGO LOGISTICS
# SPDX-License-Identifier: AGPL-3.0
"""Retry-safe HaulBot source identities persisted by the native Session."""


def select_new_messages(known, incoming):
    """Reject a reused source identity with changed content before any append.

    Deterministic message IDs carry both the source and original request digest.
    Native privacy protection may change the body but preserves this identity.
    """
    identities = {
        (message.id.split("_")[1], tuple(message.id.split("_")[3:])): message.id
        for message in known
        if message.id.startswith("hb_")
    }
    result = []
    for message in incoming:
        key = (message.id.split("_")[1], tuple(message.id.split("_")[3:]))
        previous = identities.get(key)
        if previous is not None and previous != message.id:
            raise ValueError("HaulBot source event was reused with different content")
        if previous is None:
            identities[key] = message.id
            result.append(message)
    return result
