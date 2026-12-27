"""One-way Telegram channel to Atoll bridge."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("tg-atoll-bridge")
except PackageNotFoundError:  # pragma: no cover
    __version__ = "0.0.0+dev"
