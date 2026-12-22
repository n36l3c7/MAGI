"""Errors of the backup commands."""


class BackupError(Exception):
    """A user-facing error; the message never contains secrets or connection passwords."""
