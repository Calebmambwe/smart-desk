"""macOS Keychain credential retrieval for sync-mcp.

All credential reads use the macOS `security` CLI — never log the returned value.
"""

from __future__ import annotations

import logging
import subprocess

logger = logging.getLogger("smart-desk.sync-mcp.keychain")


def get_gcs_credentials(service_name: str) -> str:
    """Retrieve a GCS credential from the macOS Keychain by service name.

    Uses `security find-generic-password -s <service_name> -w` to retrieve
    the password field only.

    Args:
        service_name: The Keychain service name under which the credential is stored.

    Returns:
        The credential string (stripped of trailing whitespace).

    Raises:
        RuntimeError: If the `security` command exits with a non-zero status code,
            indicating the credential was not found or access was denied.
    """
    result = subprocess.run(
        ["security", "find-generic-password", "-s", service_name, "-w"],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        logger.error(
            "Keychain lookup failed service=%s returncode=%d stderr=%s",
            service_name,
            result.returncode,
            result.stderr.strip(),
        )
        raise RuntimeError(
            f"Failed to retrieve credential for service '{service_name}' from Keychain "
            f"(exit code {result.returncode}): {result.stderr.strip()}"
        )
    # Log retrieval success without logging the credential content
    logger.info("Keychain lookup succeeded service=%s", service_name)
    return result.stdout.strip()
