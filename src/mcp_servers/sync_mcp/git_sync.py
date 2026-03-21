"""Git auto-snapshot operations for sync-mcp.

Safety constraints:
- Only pushes to branches matching the ``wip/`` prefix.
- Uses ``--force-with-lease`` to avoid overwriting others' work.
- Always restores the original branch on completion or error.
"""

from __future__ import annotations

import logging
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import yaml

logger = logging.getLogger("smart-desk.sync-mcp.git")

_PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "release"})
_CONFIG_PATH = Path(__file__).parent.parent.parent / "config" / "sync_targets.yaml"


def _run_git(args: list[str], repo_path: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in the given repo directory.

    Args:
        args: git sub-command and arguments (without the leading ``git``).
        repo_path: Absolute path to the repository root.

    Returns:
        The completed subprocess result.
    """
    return subprocess.run(
        ["git", "-C", repo_path, *args],
        capture_output=True,
        text=True,
    )


def commit_and_push(
    repo_path: str,
    branch: str = "wip/auto-snapshot",
    message: str | None = None,
) -> dict[str, object]:
    """Stage all changes, commit, and push to a wip/ branch.

    The function:

    1. Validates that ``branch`` starts with ``wip/`` (refuses ``main``/``master``).
    2. Records the current branch so it can be restored afterwards.
    3. Checks out (or creates) the target branch with ``checkout -B``.
    4. Stages everything with ``add -A``.
    5. Commits with an auto-generated message when ``message`` is None.
    6. Pushes with ``--force-with-lease``.
    7. Restores the original branch.

    Args:
        repo_path: Absolute path to a git repository root.
        branch: Target branch name.  Must start with ``wip/``.
        message: Commit message.  Defaults to
            ``"chore: auto-snapshot <ISO timestamp>"``.

    Returns:
        ``{"success": bool, "committed": bool, "pushed": bool, "sha": str,
        "branch": str, "error": str | None}``
    """
    # Safety: refuse to push to protected branches
    if not branch.startswith("wip/"):
        return {
            "success": False,
            "committed": False,
            "pushed": False,
            "sha": "",
            "branch": branch,
            "error": (
                f"Refusing to push to branch '{branch}'. "
                "Only 'wip/*' branches are allowed for auto-snapshots."
            ),
        }

    branch_lower = branch.lower()
    for protected in _PROTECTED_BRANCHES:
        if protected in branch_lower:
            return {
                "success": False,
                "committed": False,
                "pushed": False,
                "sha": "",
                "branch": branch,
                "error": (
                    f"Refusing to push: branch name '{branch}' contains protected name "
                    f"'{protected}'."
                ),
            }

    # Capture the original branch to restore afterwards
    original_result = _run_git(["branch", "--show-current"], repo_path)
    original_branch = original_result.stdout.strip() or "HEAD"

    committed = False
    pushed = False
    sha = ""

    try:
        # Checkout (or create) the target branch
        checkout_result = _run_git(["checkout", "-B", branch], repo_path)
        if checkout_result.returncode != 0:
            return {
                "success": False,
                "committed": False,
                "pushed": False,
                "sha": "",
                "branch": branch,
                "error": f"git checkout failed: {checkout_result.stderr.strip()}",
            }

        # Stage all changes
        add_result = _run_git(["add", "-A"], repo_path)
        if add_result.returncode != 0:
            return {
                "success": False,
                "committed": False,
                "pushed": False,
                "sha": "",
                "branch": branch,
                "error": f"git add failed: {add_result.stderr.strip()}",
            }

        # Build commit message
        if message is None:
            timestamp = datetime.now(UTC).isoformat()
            message = f"chore: auto-snapshot {timestamp}"

        # Commit — handle "nothing to commit" gracefully
        commit_result = _run_git(["commit", "-m", message], repo_path)
        if commit_result.returncode == 0:
            committed = True
        elif (
            "nothing to commit" in commit_result.stdout
            or "nothing to commit" in commit_result.stderr
        ):
            logger.info("git commit: nothing to commit in repo=%s", repo_path)
            committed = False
        else:
            return {
                "success": False,
                "committed": False,
                "pushed": False,
                "sha": "",
                "branch": branch,
                "error": f"git commit failed: {commit_result.stderr.strip()}",
            }

        # Push with --force-with-lease
        push_result = _run_git(["push", "origin", branch, "--force-with-lease"], repo_path)
        if push_result.returncode == 0:
            pushed = True
        else:
            logger.warning(
                "git push failed repo=%s branch=%s: %s",
                repo_path,
                branch,
                push_result.stderr.strip(),
            )

        # Capture the SHA of HEAD after the commit (or the existing HEAD)
        sha_result = _run_git(["rev-parse", "HEAD"], repo_path)
        sha = sha_result.stdout.strip() if sha_result.returncode == 0 else ""

        return {
            "success": pushed or (committed and not pushed),
            "committed": committed,
            "pushed": pushed,
            "sha": sha,
            "branch": branch,
            "error": None
            if pushed
            else (f"Push failed: {push_result.stderr.strip()}" if committed else None),
        }

    finally:
        # Always restore original branch, even on error
        if original_branch and original_branch != branch:
            restore_result = _run_git(["checkout", original_branch], repo_path)
            if restore_result.returncode != 0:
                logger.warning(
                    "Failed to restore original branch original=%s repo=%s",
                    original_branch,
                    repo_path,
                )


def sync_status() -> dict[str, object]:
    """Report configured sync targets from sync_targets.yaml.

    For v1, this reads the configuration and reports what is configured.
    Last-sync-time tracking is deferred to a future implementation.

    Returns:
        ``{"success": bool, "targets": {...}, "error": str | None}``
    """
    try:
        config_path = _CONFIG_PATH
        if not config_path.exists():
            return {
                "success": True,
                "targets": {"gcs": [], "git": []},
                "config_path": str(config_path),
                "note": "No sync_targets.yaml found — no targets configured.",
                "error": None,
            }

        with config_path.open() as f:
            raw = yaml.safe_load(f)

        config: dict[str, object] = raw if isinstance(raw, dict) else {}
        gcs_targets: list[object] = config.get("gcs") or []  # type: ignore[assignment]
        git_targets: list[object] = config.get("git") or []  # type: ignore[assignment]

        # Filter out None entries (YAML null from commented-out blocks)
        gcs_list = (
            [t for t in gcs_targets if t is not None] if isinstance(gcs_targets, list) else []
        )
        git_list = (
            [t for t in git_targets if t is not None] if isinstance(git_targets, list) else []
        )

        return {
            "success": True,
            "targets": {
                "gcs": gcs_list,
                "git": git_list,
            },
            "config_path": str(config_path),
            "note": "last_sync_time tracking is not yet implemented (v1).",
            "error": None,
        }

    except Exception as exc:
        logger.exception("Failed to load sync_targets.yaml")
        return {"success": False, "targets": {}, "error": str(exc)}
