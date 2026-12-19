"""Advisory authorization.

Anonymous V1.5 records authorization; it does not enforce it.  A record
carries a scope, a justification, an issuer and a badge.  The badge is
what the operator sees attached to the work.
"""

from .authz import (
    AuthorizationBadge,
    build_badge,
    issue_authorization,
    list_authorizations,
    scope_of,
    summarize,
)

__all__ = [
    "AuthorizationBadge",
    "build_badge",
    "issue_authorization",
    "list_authorizations",
    "scope_of",
    "summarize",
]
