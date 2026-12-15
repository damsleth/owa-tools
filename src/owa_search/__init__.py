"""owa-search - one ranked search across files, mail, Teams, calendar and connectors."""

from owa_core.version import suite_version

__version__ = suite_version()

from .cli import main  # noqa: E402

__all__ = ["main", "__version__"]
