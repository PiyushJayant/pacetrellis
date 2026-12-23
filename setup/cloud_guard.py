"""Local safeguards for operator commands. The wrapper verifies billing and active project."""

import os
import re

BILLING_GATES = {
    "PHASE5_ACTIVE": "true",
    "ENABLE_BILLABLE_PHASE": "true",
    "BILLING_ACK": "I_ACKNOWLEDGE_GCP_CHARGES",
}


def require_phase5(project: str, *actions: str) -> None:
    if (
        any(os.getenv(name) != expected for name, expected in BILLING_GATES.items())
        or not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
        or project != os.getenv("GOOGLE_CLOUD_PROJECT")
        or project != os.getenv("PHASE5_APPROVED_PROJECT")
        or not os.getenv("PHASE5_APPROVED_ACTION")
        or os.getenv("PHASE5_APPROVED_ACTION") not in actions
    ):
        raise RuntimeError("Phase 5 requires explicit approval for this action and project")
