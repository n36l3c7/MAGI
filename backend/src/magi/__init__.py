"""MAGI: knowledge and LLM engine for a cybersecurity team."""

import tomllib
from importlib.metadata import version
from pathlib import Path


def _version() -> str:
    """From ``pyproject.toml`` in a source checkout, where the installed metadata can be of
    an earlier version; from the metadata anywhere else."""
    try:
        text = (Path(__file__).parents[2] / "pyproject.toml").read_text(encoding="utf-8")
        project = tomllib.loads(text).get("project", {})
    except (OSError, tomllib.TOMLDecodeError):
        project = {}
    if project.get("name") == "magi":
        return str(project["version"])
    return version("magi")


__version__ = _version()
