"""Offline, auditable migration tooling for XACIONA database modernization.

These tools are intentionally separate from the application runtime. Migration
commands must never be exposed as HTTP endpoints.
"""

__all__ = ["pg4_preflight"]
