# Compatibility layer for transmit-to-telegram's search sandbox.
# helpers_upstream.py is qBittorrent's nova3/helpers.py, vendored unmodified (see its header).
# Older plugins import names that upstream has since renamed; they are re-exported here.

from helpers_upstream import *  # noqa: F401,F403
from helpers_upstream import _headers as headers  # noqa: F401  (renamed upstream)
