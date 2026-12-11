"""Deprecated alias for :mod:`pytagmanager.squid_crm`.

The package is named after the Squid-CRM repository. This alias keeps existing
``import pytagmanager.squid`` code working and will be removed in a future
release.
"""

import warnings

from pytagmanager.squid_crm import *  # noqa: F401,F403

warnings.warn(
    "pytagmanager.squid is deprecated; import pytagmanager.squid_crm instead",
    DeprecationWarning,
    stacklevel=2,
)
