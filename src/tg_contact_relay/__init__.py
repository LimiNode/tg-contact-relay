"""Contact Relay service package."""
from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version('tg-contact-relay')
except PackageNotFoundError:
    __version__ = 'development'
