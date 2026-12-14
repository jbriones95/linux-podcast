import os
from pathlib import Path

from . import __version__

APP_ID = "io.postcast.Postcast"
APP_NAME = "Postcast"
APP_DISPLAY_NAME = "Postcast"
APP_VERSION = __version__
USER_AGENT = f"Postcast/{APP_VERSION} (postmarketOS; +https://github.com/jbriones)"


def _xdg_base(env_name, fallback):
    """XDG spec: relative values in env vars must be ignored."""
    value = os.environ.get(env_name)
    if value and Path(value).is_absolute():
        return Path(value)
    return fallback


def _private_dir(base):
    d = Path(base) / APP_ID
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def data_dir() -> Path:
    return _private_dir(_xdg_base("XDG_DATA_HOME", Path.home() / ".local" / "share"))


def cache_dir() -> Path:
    return _private_dir(_xdg_base("XDG_CACHE_HOME", Path.home() / ".cache"))


def db_path() -> Path:
    return data_dir() / "library.db"


def artwork_cache_dir() -> Path:
    d = cache_dir() / "artwork"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def default_download_dir() -> Path:
    base = _xdg_base("XDG_DOWNLOAD_DIR", Path.home())
    d = base / "Podcasts"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_unlink(path, allowed_root=None):
    """Unlink a file, refusing paths outside allowed_root when one is given."""
    target = Path(path)
    if allowed_root is not None:
        root = Path(allowed_root).resolve()
        resolved = target.resolve() if target.exists() else (root / target.name)
        # For existing files resolve() is on the real path; for missing ones just refuse.
        if not target.exists():
            return False
        resolved = target.resolve()
        if resolved != root and root not in resolved.parents:
            return False
    try:
        target.unlink(missing_ok=True)
    except OSError:
        return False
    return True
