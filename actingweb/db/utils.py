"""
Database utility functions shared across backends.

This module provides defensive data handling utilities that protect against
malformed input, particularly when dealing with untrusted data from remote peers
in distributed actor-to-actor communication.

Key Functions
-------------

sanitize_json_data()
    Recursively sanitizes data to ensure valid UTF-8 and JSON encoding.
    Critical for handling untrusted data from remote actors that may contain
    malformed Unicode sequences.

    **Why Sanitization is Needed:**

    Remote actors may send malformed Unicode data (intentionally or due to bugs)
    that breaks Python's JSON encoder. Specifically:

    - **Unicode surrogates**: Invalid UTF-16 pairs (U+D800 through U+DFFF) that
      cannot be encoded in UTF-8. These occur when data is improperly decoded
      from UTF-16 or when corrupted data is transmitted.

    - **Invalid UTF-8 sequences**: Byte sequences that don't form valid UTF-8
      characters, often from binary data incorrectly treated as text.

    Without sanitization, these sequences cause ``json.dumps()`` to raise
    ``UnicodeEncodeError`` when preparing subscription callbacks or storing
    data, resulting in HTTP 500 errors and data loss.

    **When to Use:**

    Apply sanitization to all data received from remote peers before storage:

    - Subscription callback data (diff and resync payloads)
    - Property values from remote peer synchronization
    - RemotePeerStore operations
    - Any data from untrusted sources before database writes

    The sanitization process replaces invalid sequences with Unicode replacement
    character (U+FFFD �) and logs warnings when modifications occur, enabling
    security monitoring and debugging.

ensure_timezone_aware_iso()
    Converts datetime objects to timezone-aware ISO 8601 strings. Ensures
    consistent timestamp formatting across database backends.

See Also
--------
- RemotePeerStore.apply_callback_data() in actingweb/remote_storage.py
- DbAttribute.set_attr() in actingweb/db/dynamodb/attribute.py
- DbProperty.set() in actingweb/db/postgresql/property.py
"""

import logging
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)


def mask_row_name(name: str | None) -> str:
    """A row name as a log line may show it: the first eight characters and
    ``...`` for a name of 24 characters or more, ``***`` for anything
    shorter or containing ``@``.

    Every token and code the library names a row by is at least 32 random
    characters, so eight of them identify the row without handing out the
    credential; a short name (or an address, such as a creator's) could be
    most of what it names.
    """
    if not name or len(name) < 24 or "@" in name:
        return "***"
    return f"{name[:8]}..."


def ensure_timezone_aware_iso(dt: datetime) -> str:
    """
    Convert datetime to ISO string, ensuring UTC timezone if none exists.

    Args:
        dt: datetime object to convert

    Returns:
        ISO 8601 formatted string with timezone information

    Example:
        >>> from datetime import datetime
        >>> dt = datetime(2024, 1, 15, 10, 30)
        >>> ensure_timezone_aware_iso(dt)
        '2024-01-15T10:30:00+00:00'
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.isoformat()


def sanitize_json_data(data: Any, *, log_source: str = "") -> Any:
    """
    Recursively sanitize data to ensure valid UTF-8 and JSON encoding.

    Removes Unicode surrogate characters (invalid UTF-16 pairs) and other
    problematic characters that break JSON encoding. This is critical for
    handling untrusted data from remote peers.

    Args:
        data: Data to sanitize (dict, list, str, or primitive)
        log_source: Optional source identifier for logging (e.g., "peer:abc123")

    Returns:
        Sanitized copy of data safe for JSON encoding

    Example:
        >>> # String with surrogate characters
        >>> bad_str = "test\\uD800data"
        >>> sanitize_json_data(bad_str)
        'test\ufffddata'  # Surrogate replaced with replacement character
    """

    if isinstance(data, str):
        try:
            # Attempt to encode/decode to detect surrogates
            data.encode("utf-8", errors="strict")
            return data
        except UnicodeEncodeError:
            # Replace surrogates and other invalid characters
            sanitized = data.encode("utf-8", errors="replace").decode(
                "utf-8", errors="replace"
            )
            if log_source:
                logger.warning(
                    f"Sanitized invalid Unicode in string from {log_source}: "
                    f"replaced {len(data) - len(sanitized.encode('utf-8'))} bytes"
                )
            return sanitized

    elif isinstance(data, dict):
        sanitized_dict = {}
        for key, value in data.items():
            # Sanitize both key and value
            sanitized_key = sanitize_json_data(key, log_source=log_source)
            sanitized_value = sanitize_json_data(value, log_source=log_source)
            sanitized_dict[sanitized_key] = sanitized_value
        return sanitized_dict

    elif isinstance(data, list):
        sanitized_list = [
            sanitize_json_data(item, log_source=log_source) for item in data
        ]
        return sanitized_list

    elif isinstance(data, tuple):
        # Preserve tuples (though rare in JSON)
        return tuple(sanitize_json_data(item, log_source=log_source) for item in data)

    else:
        # Primitives (int, float, bool, None) pass through unchanged
        return data


def serialize_property_value(value: Any) -> str | None:
    """Encode a property value the way every property write stores it.

    A string is stored as it is, after its lone surrogates are replaced; any
    other value is stored as its JSON text (``str(value)`` when JSON cannot
    encode it). ``None`` is returned for a value a write stores as a delete:
    ``None`` and ``""``. ``0``, ``False``, ``[]`` and ``{}`` encode to
    non-empty JSON text and are stored.

    ``DbProperty.set()`` and the conditional writes of both backends call
    this one function, so a conditional write stores the bytes a plain
    write stores.
    """
    import json

    if value is not None and not isinstance(value, str):
        try:
            # Defensive sanitization of own data before JSON encoding
            value = json.dumps(sanitize_json_data(value, log_source="property"))
        except (TypeError, ValueError):
            value = str(value)
    elif isinstance(value, str):
        # Surrogates in pre-serialized JSON strings bypass json.dumps
        # sanitization and corrupt storage.
        value = sanitize_json_data(value, log_source="property")
    if not value:
        return None
    return str(value)
