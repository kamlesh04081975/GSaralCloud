"""
core/aws/secrets.py
-------------------
Secrets Manager integration.

On EKS the pod assumes an IAM role through IRSA (IAM Roles for Service
Accounts) and reads its own secrets directly from Secrets Manager at
startup. Nothing sensitive is written into a Kubernetes Secret, so nothing
sensitive sits in etcd, appears in `kubectl get secret -o yaml`, or leaks
through a namespace-scoped RBAC mistake.

This runs only when APP_ENV=aws. Locally the module is never imported, which
is why the local repo needs no boto3 and no AWS account.

Failure policy: loudly. A pod that cannot read its database password should
crash on startup and be visible in `kubectl get pods`, not boot into a
degraded state and quietly fall back to an in-process store while serving
what looks like a working assessment.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# Environment variables the secret payload may populate. Anything else in
# the secret is ignored, so adding a key to Secrets Manager cannot silently
# override an unrelated setting.
ALLOWED_KEYS = {
    "ANTHROPIC_API_KEY",
    "POSTGRES_PASSWORD",
    "POSTGRES_USER",
    "POSTGRES_HOST",
    "POSTGRES_DB",
    "REDIS_HOST",
    "JWT_SECRET",
    "DEMO_USER",
    "DEMO_PASSWORD",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
}


class SecretsError(RuntimeError):
    pass


def _client(region: str):
    try:
        import boto3
    except ImportError as exc:  # pragma: no cover
        raise SecretsError(
            "APP_ENV=aws requires boto3. It is in requirements.txt; "
            "the image may have been built from a stale requirements file."
        ) from exc
    return boto3.client("secretsmanager", region_name=region)


def fetch_secret(secret_id: str, region: str) -> Dict[str, Any]:
    """Read one JSON secret. Raises SecretsError with an actionable message."""
    client = _client(region)
    try:
        resp = client.get_secret_value(SecretId=secret_id)
    except Exception as exc:
        raise SecretsError(
            f"Could not read secret '{secret_id}' in {region}: {exc}\n"
            "Check that the IRSA role is annotated on the service account and "
            "that its policy grants secretsmanager:GetSecretValue on this ARN. "
            "Verify with: kubectl describe sa gsaral-mra -n gsaral-mra"
        ) from exc

    raw = resp.get("SecretString")
    if not raw:
        raise SecretsError(f"Secret '{secret_id}' has no SecretString (binary secrets unsupported).")

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SecretsError(
            f"Secret '{secret_id}' is not valid JSON. Expected a flat object, "
            'for example: {"POSTGRES_PASSWORD":"...","JWT_SECRET":"..."}'
        ) from exc

    if not isinstance(data, dict):
        raise SecretsError(f"Secret '{secret_id}' must be a JSON object, got {type(data).__name__}.")
    return data


def load_into_environment(
    secret_id: Optional[str] = None,
    region: Optional[str] = None,
    override: bool = False,
) -> int:
    """
    Hydrate os.environ from Secrets Manager before Settings is constructed.

    `override=False` means an explicitly set environment variable wins over
    the secret. That ordering matters during an incident: an operator can
    override a single value with `kubectl set env` without having to edit and
    re-version the whole secret.

    Returns the number of keys applied.
    """
    secret_id = secret_id or os.getenv("SECRETS_MANAGER_SECRET_ID")
    region = region or os.getenv("AWS_REGION", "ap-south-1")

    if not secret_id:
        logger.info("SECRETS_MANAGER_SECRET_ID not set; skipping Secrets Manager load")
        return 0

    data = fetch_secret(secret_id, region)
    applied = skipped = ignored = 0

    for key, value in data.items():
        k = key.upper()
        if k not in ALLOWED_KEYS:
            ignored += 1
            continue
        if not override and os.getenv(k):
            skipped += 1
            continue
        os.environ[k] = str(value)
        applied += 1

    # Key NAMES only. Never log a value.
    logger.info(
        "Secrets Manager: applied %d, skipped %d already set, ignored %d unrecognised (from %s)",
        applied, skipped, ignored, secret_id,
    )
    return applied


def bootstrap() -> None:
    """
    Called from app startup before Settings is read.

    Deliberately allowed to raise. See the failure policy in the module
    docstring: a pod without its secrets must not start.
    """
    if os.getenv("APP_ENV", "local").lower() != "aws":
        return
    load_into_environment()
