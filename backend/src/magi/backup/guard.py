"""The mark of a restore that did not finish, and the start-up check that honours it.

``restore`` writes the marker in the data directory before it changes anything, and removes it
once the closing step is done (``service``). In between the database may hold what was under way
at the archive date, with every login session still valid: nothing may work on it. The data
directory is the one place both commands and the API have: with Compose, the same volume.
"""

import json
import logging
from pathlib import Path

from magi.config import get_settings

log = logging.getLogger(__name__)

MARKER = "restore-in-progress.json"
AGAIN = "python -m magi.cli restore ARCHIVE --force"


class RestoreUnfinished(RuntimeError):
    """MAGI may not start."""


def interrupted_restore(data_dir: Path) -> str | None:
    """What a restore that did not finish left behind, None when there is none. A marker that
    cannot be looked at counts as one: only its absence says that there is none."""
    marker = data_dir / MARKER
    try:
        state = json.loads(marker.read_text(encoding="utf-8"))
        previous, staging, step = state["previous"], state["staging"], state["step"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return (
            f"Cannot tell whether a restore was interrupted: its marker {marker} cannot be read "
            f"({type(exc).__name__}). If the file is there, run the restore again to the end: "
            f"{AGAIN}"
        )
    files = (
        "there were no previous original files"
        if previous is None
        else f"the previous original files are in {previous} (or still in "
        f"{data_dir / 'originals'} if it does not exist)"
    )
    message = (
        f"A restore started {state.get('started')} did not finish: "
        + (
            "the database had been restored, but what the archive left under way was not closed"
            if step == "revoke"
            else "the database may or may not have been restored"
        )
        + f"; {files}; {staging}, if it exists, holds an unencrypted database dump. "
        f"Run the restore again to the end: {AGAIN}"
    )
    if step != "revoke":
        message += (
            f". Only if the database was not restored, you can go on with it instead: put the "
            f"previous original files back, delete {staging}, then {marker}"
        )
    return message


def refuse_unfinished() -> None:
    """Called before anything works on the database. Raises ``RestoreUnfinished``."""
    data_dir = get_settings().data_dir.resolve()
    if (found := interrupted_restore(data_dir)) is not None:
        log.critical("MAGI does not start. %s", found)
        raise RestoreUnfinished(found)
    if not data_dir.exists():
        log.warning(
            "The data directory %s does not exist: if a restore was run with another "
            "MAGI_DATA_DIR, whether it finished is not known here",
            data_dir,
        )
