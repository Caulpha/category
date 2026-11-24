"""Compatibility shim for the standalone :mod:`multae` package.

The container implementation lives in ``multae.core`` so it can be reused by
other applications without importing the GTK UI.  Existing callers in
``category_app`` keep importing this module.
"""

from multae.core import *  # noqa: F401,F403
from multae.core import (  # noqa: F401
    HEADER_CRC_OFFSET,
    HEADER_SIZE,
    HEADER_STRUCT,
    HEADER_V1_CRC_OFFSET,
    HEADER_V1_STRUCT,
    PACKET_STRUCT,
    PACKET_V1_KIND_MEDIA,
    PACKET_V1_KIND_TEXT,
    PACKET_V1_STRUCT,
    _header_crc,
)
