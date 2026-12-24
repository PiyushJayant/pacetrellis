"""Bind a Cloud Run Job invocation to its approved deployment or execution override.

These checks guard against accidental execution and mismatched arguments. IAM
controls who can deploy jobs, run them and supply execution overrides.
"""

from __future__ import annotations

import os
import re

from productivity_intelligence.resource_names import RUN_JOB_ID

RESOURCE_NAME = r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"


def require_job(action: str) -> str:
    """Return the project only when the deployed scope matches this execution."""
    project = os.getenv("GOOGLE_CLOUD_PROJECT", "")
    job = os.getenv("CLOUD_RUN_JOB", "")
    execution = os.getenv("CLOUD_RUN_EXECUTION", "")
    if (
        not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", project)
        or not re.fullmatch(RUN_JOB_ID, job)
        or not re.fullmatch(RESOURCE_NAME, execution)
        or execution.rpartition("-")[0] != job
        or os.getenv("APPROVED_JOB_SCOPE") != f"{project}/{job}/{action}"
    ):
        raise RuntimeError("Cloud Run job approval is missing or mismatched")
    return project


def approved_instance_uri(action: str) -> str:
    """Use the exact validated target for the connection, before loading credentials."""
    project = require_job(action)
    target = os.getenv("ALLOYDB_INSTANCE_URI", "")
    if not re.fullmatch(
        rf"projects/{re.escape(project)}/locations/{RESOURCE_NAME}/"
        rf"clusters/{RESOURCE_NAME}/instances/{RESOURCE_NAME}",
        target,
    ):
        raise RuntimeError("AlloyDB target must belong to the approved job project")
    return target
