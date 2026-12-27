"""Compatibility re-export: the approval notifier lives in app.approval_notifier.

Kept so proxy modules and tests that imported ``app.proxy.approval_notifier``
keep resolving to the same process-wide notifier without either side importing
across the API/proxy package boundary.
"""

from __future__ import annotations

from app.approval_notifier import CHANNEL as CHANNEL
from app.approval_notifier import ApprovalNotifier as ApprovalNotifier
from app.approval_notifier import notifier as notifier
