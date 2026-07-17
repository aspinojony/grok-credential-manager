"""Relay / management site adapters."""

from .base import AdapterError, AuthSiteAdapter, CredentialInfo
from .registry import (
    adapter_catalog,
    build_adapter,
    get_adapter_for_site,
    list_adapter_types,
)

__all__ = [
    "AdapterError",
    "AuthSiteAdapter",
    "CredentialInfo",
    "adapter_catalog",
    "build_adapter",
    "get_adapter_for_site",
    "list_adapter_types",
]
