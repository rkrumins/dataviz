"""The activity catalogue: what every event is, and how it reads.

One place answers, for any event type the platform emits:

* how it reads to a person — a severity and a one-line summary (the
  ``_EVENT_META`` table the audit lens has always used, moved here so the
  relay, the activity API and ``/admin/audit`` share one copy);
* what it IS in the activity ledger — its category, who may read it
  (``audience``), whether it succeeded, who did it, to what, where and why
  (:func:`project`).

:func:`project` is pure: event in, column values out, no I/O. The relay calls
it once per event when the event enters the ledger, and again whenever
:data:`PROJECTION_VERSION` moves, so a rule improved here re-classifies
history without a data migration. It never raises — an event it cannot read
still gets a fallback projection, because one malformed payload must not stop
the relay behind it.

Imports are the standard library and ``backend.app.common`` only, so the
aggregation control plane can load this without the web tier's auth setup.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from backend.common.service_accounts import is_service_account
from backend.app.common.activity_context import (
    API_KEY_KEY,
    CORRELATION_KEY,
    STATED_REASON_KEY,
    clean_reason,
    clean_text,
    valid_correlation_id,
)


# Phase 8: per-event display metadata. Each entry maps a known
# event_type to (severity, summary-builder). The summary builder
# receives the decoded payload dict and returns a one-line human
# sentence. Missing payload keys are tolerated — the builder uses
# ``.get`` with sensible fallbacks so a malformed event never raises
# inside the response serialisation path.
def _summary_role_changed(p: dict) -> str:
    role = p.get("new_role") or "?"
    return f"Global role changed → {role}"


def _summary_ws_member_bound(p: dict) -> str:
    role = p.get("role") or "?"
    ws = p.get("workspace_id") or "?"
    expiry = p.get("expires_at")
    suffix = f" (expires {expiry[:10]})" if expiry else ""
    return f"Bound as {role} in {ws}{suffix}"


def _summary_ws_member_revoked(p: dict) -> str:
    role = p.get("role") or "?"
    ws = p.get("workspace_id") or "?"
    killed = p.get("sessions_revoked") or 0
    suffix = f" (killed {killed} session{'s' if killed != 1 else ''})" if killed else ""
    return f"{role} revoked from {ws}{suffix}"


def _summary_ws_expiry(p: dict) -> str:
    new = p.get("new_expires_at")
    if new is None:
        return f"Cleared expiry on {p.get('role') or '?'} in {p.get('workspace_id') or '?'}"
    return f"Expiry updated → {new[:10]} ({p.get('role') or '?'} in {p.get('workspace_id') or '?'})"


def _summary_ws_access(p: dict, what: str) -> str:
    return f"{what} {p.get('role') or '?'} in {p.get('workspace_id') or '?'}"


def _summary_access_review(verb: str):
    def _build(p: dict) -> str:
        ws = p.get("workspace_id") or "?"
        if "kept" in p or "removed" in p:
            return f"Access review of {ws} {verb}: {p.get('kept', 0)} kept, {p.get('removed', 0)} removed"
        return f"Access review of {ws} {verb}"
    return _build


def _summary_role_lifecycle(verb: str):
    def _build(p: dict) -> str:
        return f"Role '{p.get('name') or '?'}' {verb}"
    return _build


def _summary_cascade(p: dict) -> str:
    n = p.get("users_revoked") or 0
    role = p.get("role_name") or "?"
    return f"Role '{role}' update cascade-revoked {n} user{'s' if n != 1 else ''}"


def _summary_ws_roles_cascaded(p: dict) -> str:
    n = len(p.get("roles_removed") or [])
    ws = p.get("workspace_id") or "?"
    return f"Workspace {ws} deletion cascaded {n} role{'s' if n != 1 else ''}"


def _summary_view_grant(verb: str):
    def _build(p: dict) -> str:
        view = p.get("view_id") or "?"
        role = p.get("role") or "?"
        return f"View grant ({role}) {verb} on {view}"
    return _build


def _summary_group_lifecycle(verb: str):
    def _build(p: dict) -> str:
        return f"Group '{p.get('group_name') or p.get('group_id') or '?'}' {verb}"
    return _build


def _summary_group_membership(verb: str):
    def _build(p: dict) -> str:
        how = " by IdP group sync" if p.get("via") == "sso" else ""
        return f"User {verb} group '{p.get('group_id') or '?'}'{how}"
    return _build


def _summary_user_status(verb: str):
    def _build(p: dict) -> str:
        uid = p.get("user_id") or "?"
        return f"User {uid} {verb}"
    return _build


def _summary_identity(verb: str):
    def _build(p: dict) -> str:
        return f"SSO identity {verb} for {p.get('user_id') or '?'}"
    return _build


def _summary_access_request(verb: str):
    def _build(p: dict) -> str:
        # Requests name their workspace as the target; later events also
        # carry it as ``workspace_id``.
        ws = p.get("workspace_id") or p.get("target_id") or "?"
        return f"Access request {verb} for {ws}"
    return _build


def _summary_workspace_request(verb: str):
    def _build(p: dict) -> str:
        return f"Workspace request '{p.get('name') or p.get('request_id') or '?'}' {verb}"
    return _build


def _summary_idp_link_request(verb: str):
    def _build(p: dict) -> str:
        return (f"Link of group '{p.get('group_id') or '?'}' to IdP group "
                f"'{p.get('idp_group') or '?'}' {verb}")
    return _build


def _summary_data_request(verb: str):
    def _build(p: dict) -> str:
        return f"Data request '{p.get('title') or p.get('request_id') or '?'}' {verb}"
    return _build


def _summary_discussion(verb: str):
    def _build(p: dict) -> str:
        where = "a data source" if p.get("subject_type") == "data_source" else "a view"
        private = "private " if p.get("visibility") == "private" else ""
        return f"{verb} a {private}question about {where} ({p.get('subject_id') or '?'})"
    return _build


def _summary_idp_provider(verb: str):
    def _build(p: dict) -> str:
        slug = p.get("slug") or p.get("provider_id") or "?"
        return f"IdP provider '{slug}' {verb}"
    return _build


def _summary_backchannel_host(verb: str):
    def _build(p: dict) -> str:
        where = p.get("host") or "?"
        if p.get("port"):
            where = f"{where}:{p['port']}"
        return f"Back-channel SSO host {where} {verb}"
    return _build


def _mapping_target(t: dict) -> str:
    """One clause naming what a mapping grants. Ids are fine here — the
    reference-name pass below swaps every ``grp_``/``ws_`` token for the
    thing's actual name before the summary leaves the server."""
    if t.get("target_type") == "group_membership":
        return f"joins {t.get('target_group_id') or '?'}"
    role = t.get("role_name") or "?"
    where = t.get("scope_id") or "the organization"
    return f"gets {role} in {where}"


def _summary_sso_mapping(verb: str):
    def _build(p: dict) -> str:
        base = f"IdP group mapping {verb} ({p.get('idp_group') or '?'})"
        if p.get("role_name") or p.get("target_group_id"):
            return f"{base} → {_mapping_target(p)}"
        return base
    return _build


def _summary_sso_mapping_updated(p: dict) -> str:
    before = p.get("before") if isinstance(p.get("before"), dict) else {}
    after = p.get("after") if isinstance(p.get("after"), dict) else {}
    group = after.get("idp_group") or before.get("idp_group") or "?"
    line = f"IdP group mapping updated ({group}) → {_mapping_target(after)}"
    if before and _mapping_target(before) != _mapping_target(after):
        line += f" (was: {_mapping_target(before)})"
    return line


#: The door a password came through while single sign-on is enforced, as
#: ``user.logged_in`` records it in ``via``. Absent when passwords are on.
_PASSWORD_DOORS = {
    "break_glass": "with a break-glass account's password",
    "admin_fallback": "with a password while single sign-on was down (Super Admin)",
    "emergency_window": "with a password through emergency access",
}


def _summary_login(p: dict) -> str:
    door = _PASSWORD_DOORS.get(p.get("via") or "")
    if door:
        return f"Signed in {door}"
    provider = p.get("provider") or p.get("provider_slug") or "local"
    return f"Signed in via {provider}"


def _utc(value: Any) -> str:
    """An ISO timestamp as ``2026-10-13 18:05 UTC``; anything else as is."""
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return str(value or "?")
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def _quoted_reason(p: dict) -> str:
    why = p.get("stated_reason") or p.get("reason")
    return f" — “{why}”" if why else ""


def _summary_fallback_opened(p: dict) -> str:
    hours = p.get("hours")
    span = f" for {hours} hour{'s' if hours != 1 else ''}," if hours else ""
    return (f"Emergency password access opened{span} until {_utc(p.get('until'))}"
            f"{_quoted_reason(p)}")


def _summary_fallback_extended(p: dict) -> str:
    was = p.get("previous_until")
    return (f"Emergency password access extended to {_utc(p.get('until'))}"
            + (f" (was {_utc(was)})" if was else "") + _quoted_reason(p))


def _summary_fallback_closed(p: dict) -> str:
    was = p.get("was_until")
    if was:
        return f"Emergency password access closed early (was open until {_utc(was)})"
    return "Emergency password access closed"


#: ``auth.config.updated`` ``changes``: each switch, and what it means on
#: (index 1) and off (index 0).
_POSTURE_SWITCHES = {
    "sso_enabled": ("Single sign-on turned off", "Single sign-on turned on"),
    "allow_local_login": (
        "Passwords turned off — break-glass accounts only",
        "Passwords turned on for everyone",
    ),
    "allow_jit_provisioning": (
        "Accounts no longer created at first sign-in",
        "Accounts created at first sign-in",
    ),
    "email_first_login": (
        "Ask for an email first turned off", "Ask for an email first turned on",
    ),
}


def _summary_auth_config(p: dict) -> str:
    changes = p.get("changes") if isinstance(p.get("changes"), dict) else None
    if changes is None:
        # Recorded before changes were: the state after, not the change.
        return "SSO / login config changed"
    parts = [
        words[1 if bool(changes[key][1]) else 0]
        for key, words in _POSTURE_SWITCHES.items() if key in changes
    ] or ["SSO / login settings saved with no change"]
    acknowledged = p.get("admins_without_sso_acknowledged") or []
    if acknowledged:
        n = len(acknowledged)
        parts.append(
            f"acknowledged {n} Super Admin{'s' if n != 1 else ''} without SSO",
        )
    return "; ".join(parts)


def _summary_idp_provider_updated(p: dict) -> str:
    slug = p.get("slug") or p.get("provider_id") or "?"
    parts = []
    enabled = p.get("enabled")
    if isinstance(enabled, list) and len(enabled) == 2:
        parts.append("turned on" if enabled[1] else "turned off")
    admins = p.get("link_admin_accounts")
    if isinstance(admins, list) and len(admins) == 2:
        parts.append(
            "Link Super Admin and break-glass accounts too "
            + ("on" if admins[1] else "off"),
        )
    assurance = p.get("assurance")
    if isinstance(assurance, list) and len(assurance) == 2:
        parts.append(f"now {str(assurance[1]).capitalize()} (was {assurance[0]})")
    policy = p.get("linking_policy")
    if isinstance(policy, list) and len(policy) == 2:
        parts.append(f"account linking {policy[0]} → {policy[1]}")
    others = [k for k in (p.get("changed_settings") or []) if k != "link_admin_accounts"]
    if others:
        more = f" and {len(others) - 5} more" if len(others) > 5 else ""
        parts.append("settings changed: " + ", ".join(others[:5]) + more)
    line = f"IdP provider '{slug}' updated"
    return f"{line} — {'; '.join(parts)}" if parts else line


def _summary_system_account(p: dict) -> str:
    who = p.get("user_id") or "?"
    where = " from the server's command line" if p.get("via") == "cli" else ""
    if p.get("is_system_account"):
        return f"{who} made a break-glass account{where}"
    return f"{who} is no longer a break-glass account{where}"


#: Why a password session opened while SSO was down came to an end.
_FALLBACK_SESSION_ENDS = {
    "expired": "after 24 hours",
    "fallback_closed": "its way in closed",
}


def _summary_login_failed(p: dict) -> str:
    # ``: {reason}`` last, like every other failure line, so the reason
    # parses out for the explanation beside it. A row without one says so
    # rather than guessing which refusal it was.
    reason = p.get("reason") or "unspecified"
    email = p.get("email") or "?"
    return f"Failed password sign-in for {email}: {reason}"


def _api_key_label(p: dict) -> str:
    return f"“{p.get('key_name') or '?'}” ({p.get('token_prefix') or '?'}…)"


_API_KEY_REVOKED_BY = {
    "owner": "by its owner", "self": "with itself", "admin": "by an admin",
    "manager": "by a manager", "purged": "as its deleted service account was purged",
}


def _summary_api_key_revoked(p: dict) -> str:
    how = _API_KEY_REVOKED_BY.get(p.get("reason"), "")
    return f"API key {_api_key_label(p)} revoked {how}".rstrip()


def _service_account_name(p: dict) -> str:
    return p.get("name") or p.get("user_id") or "?"


def _summary_service_account(verb: str) -> Callable[[dict], str]:
    return lambda p: f"Service account “{_service_account_name(p)}” {verb}"


def _summary_service_account_manager(added: bool) -> Callable[[dict], str]:
    def build(p: dict) -> str:
        who = p.get("manager_name") or p.get("manager_id") or "?"
        if p.get("manager_type") == "group":
            who = f"The team {who}"
        handed = " (handed over)" if p.get("via") == "hand_over" else ""
        manages = "now manages" if added else "no longer manages"
        return f"{who} {manages} service account “{_service_account_name(p)}”{handed}"
    return build


def _summary_api_key_updated(p: dict) -> str:
    renamed = ((p.get("changes") or {}).get("name") or {}).get("to")
    if renamed:
        return f"API key {_api_key_label(p)} renamed to “{renamed}”"
    return f"API key {_api_key_label(p)} description changed"


def _summary_api_key_refused(p: dict) -> str:
    return (
        f"API key {_api_key_label(p)} refused from {p.get('client_ip') or '?'}: "
        f"{p.get('reason') or 'unspecified'}"
    )


def _summary_session_revoked(p: dict) -> str:
    reason = p.get("reason") or "unspecified"
    n = p.get("sessions_killed") or 1
    return f"Session revoked ({reason}, {n} kill{'s' if n != 1 else ''})"


def _summary_workspace_lifecycle(verb: str):
    def _build(p: dict) -> str:
        name = p.get("name") or p.get("workspace_id") or "?"
        return f"Workspace '{name}' {verb}"
    return _build


def _summary_sso_failure(p: dict) -> str:
    # ``ref`` leads the line: it is the handle the stuck user was shown on
    # the login page, so an admin pastes it into the filter and lands here.
    ref = p.get("ref")
    slug = p.get("provider_slug") or "?"
    reason = p.get("reason") or "unknown"
    lead = f"[{ref}] " if ref else ""
    who = p.get("email") or p.get("user_id")
    for_who = f" for {who}" if who else ""
    return f"{lead}Sign-in via {slug} failed{for_who}: {reason}"


def _summary_sso_user(verb: str) -> callable:
    def _build(p: dict) -> str:
        who = p.get("email") or p.get("user_id") or "?"
        return f"{who} {verb} {p.get('provider_slug') or 'an IdP'}"
    return _build


def _summary_sso_denied(p: dict) -> str:
    who = p.get("email") or p.get("user_id") or "?"
    reasons = p.get("deny_reasons") or p.get("reason")
    if isinstance(reasons, (list, tuple)):
        reasons = ", ".join(str(r) for r in reasons)
    slug = p.get("provider_slug") or "an IdP"
    return f"Refused {who} from {slug}" + (f": {reasons}" if reasons else "")


#: Why an SSO session ended, as ``user.sso_session_expired`` records it.
#: Events written before the reason was recorded carry none and read as
#: before.
_SSO_EXPIRY_REASONS = {
    "reauth_ceiling": ", daily re-authentication",
    "idle": ", idle",
    "absolute": ", maximum session age",
}


def _summary_session_refused(p: dict) -> str:
    return (
        f"Session renewal refused for {p.get('user_id') or '?'}: "
        f"{p.get('reason') or 'unknown'}"
    )


def _summary_session_ended_upstream(p: dict) -> str:
    return (
        f"SSO session for {p.get('user_id') or '?'} ended by "
        f"{p.get('provider_slug') or 'its IdP'}: {p.get('reason') or 'unknown'}"
    )


#: The read modes as an administrator chose them (``platform.versioning.read_mode_changed``).
_READ_MODE_LABEL = {"latest": "always the latest", "in_place": "keep serving, update in place",
                    "beside": "keep serving, switch when ready"}


_EVENT_META: dict[str, tuple[str, callable]] = {
    # ── critical: role / identity changes / forced revocation
    "user.role_changed": ("critical", _summary_role_changed),
    "user.suspended": ("critical", _summary_user_status("suspended")),
    "user.rejected": ("critical", _summary_user_status("rejected")),
    "user.identity.admin_linked": ("critical", _summary_identity("linked")),
    "user.identity.admin_unlinked": ("critical", _summary_identity("unlinked")),
    "user.session_revoked": ("critical", _summary_session_revoked),
    "user.sessions_ended_by_admin": (
        "critical",
        lambda p: f"Every session of {p.get('user_id') or '?'} ended by an admin",
    ),
    "auth.config.updated": ("critical", _summary_auth_config),
    "auth.config.password_fallback_opened": ("critical", _summary_fallback_opened),
    "auth.config.password_fallback_extended": (
        "critical", _summary_fallback_extended,
    ),
    "idp.outage.detected": (
        "critical",
        lambda p: (
            f"SSO connection '{p.get('slug') or '?'}' unreachable — Super "
            "Admins may sign in with a password"
        ),
    ),
    # A revoked key still being presented, or one used from an address it
    # does not allow: the key is likely in the wrong hands.
    "identity.api_key.misuse": ("critical", _summary_api_key_refused),
    "rbac.role.cascade_revoked": ("critical", _summary_cascade),
    "rbac.workspace.roles_cascaded": ("critical", _summary_ws_roles_cascaded),
    "rbac.workspace.deleted": (
        "critical", _summary_workspace_lifecycle("deleted"),
    ),

    # ── warning: revokes / deletes / denials / failed login
    "rbac.workspace.member_revoked": ("warning", _summary_ws_member_revoked),
    "rbac.view.grant_removed": ("warning", _summary_view_grant("revoked")),
    "rbac.role.deleted": ("warning", _summary_role_lifecycle("deleted")),
    "rbac.group.deleted": ("warning", _summary_group_lifecycle("deleted")),
    "rbac.group.member_removed": ("warning", _summary_group_membership("removed from")),
    "rbac.sso_mapping.deleted": ("warning", _summary_sso_mapping("deleted")),
    "idp.provider.deleted": ("warning", _summary_idp_provider("deleted")),
    "sso.backchannel_host_withdrawn": ("warning", _summary_backchannel_host("withdrawn")),
    "rbac.access_request.denied": ("warning", _summary_access_request("denied")),
    "rbac.access_request.escalated": (
        "warning", _summary_access_request("still unanswered — sent to the Org Admins"),
    ),
    "rbac.workspace.access_review_cancelled": ("warning", _summary_access_review("cancelled")),
    "identity.service_account.disabled": ("warning", _summary_service_account("disabled")),
    "identity.service_account.deleted": ("warning", _summary_service_account("deleted")),
    "identity.service_account.purged": (
        "warning", _summary_service_account("purged: its keys revoked, its roles and managers removed"),
    ),
    "identity.service_account.manager_removed": (
        "warning", _summary_service_account_manager(added=False),
    ),
    # Its reach across the whole tenancy widens: worth a reviewer's eye.
    "identity.service_account.org_read_granted": (
        "warning", _summary_service_account("can now read every workspace"),
    ),
    "user.login_failed": ("warning", _summary_login_failed),
    "user.logged_out": ("warning", lambda p: f"User {p.get('user_id') or '?'} signed out"),
    "identity.api_key.revoked": ("warning", _summary_api_key_revoked),
    "identity.api_key.rejected": ("warning", _summary_api_key_refused),

    # ── info: binds / creates / updates
    "rbac.workspace.member_bound": ("info", _summary_ws_member_bound),
    "rbac.workspace.member_expiry_updated": ("info", _summary_ws_expiry),
    "rbac.workspace.member_joined": ("info", lambda p: _summary_ws_access(p, "Joined as")),
    "rbac.workspace.access_expiring": (
        "info", lambda p: _summary_ws_access(p, "Told the person their access ends soon:"),
    ),
    "rbac.workspace.exception_retired": (
        "info", lambda p: _summary_ws_access(p, "Exception ended — the identity provider grants"),
    ),
    "rbac.workspace.access_review_started": ("info", _summary_access_review("started")),
    "rbac.workspace.access_review_completed": ("info", _summary_access_review("completed")),
    "rbac.view.grant_added": ("info", _summary_view_grant("added")),
    "rbac.role.created": ("info", _summary_role_lifecycle("created")),
    "rbac.role.updated": ("info", _summary_role_lifecycle("permissions updated")),
    "rbac.permission.updated": ("info", lambda p: f"Permission '{p.get('id') or '?'}' description updated"),
    "rbac.group.created": ("info", _summary_group_lifecycle("created")),
    "rbac.group.updated": ("info", _summary_group_lifecycle("updated")),
    "rbac.group.member_added": ("info", _summary_group_membership("added to")),
    "rbac.sso_mapping.created": ("info", _summary_sso_mapping("created")),
    "rbac.sso_mapping.updated": ("info", _summary_sso_mapping_updated),
    "idp.provider.created": ("info", _summary_idp_provider("created")),
    "idp.provider.updated": ("info", _summary_idp_provider_updated),
    "idp.outage.resolved": (
        "info",
        lambda p: f"SSO connection '{p.get('slug') or '?'}' reachable again",
    ),
    "auth.config.password_fallback_closed": ("info", _summary_fallback_closed),
    # "info", as it projected before it had a summary: a new severity would
    # mean re-projecting the whole ledger (``PROJECTION_VERSION``).
    "user.system_account_changed": ("info", _summary_system_account),
    "auth.config.password_fallback_expired": (
        "info",
        lambda p: (
            "Emergency password access closed by itself at "
            f"{_utc(p.get('until'))}"
        ),
    ),
    "sso.backchannel_host_allowed": ("info", _summary_backchannel_host("allowed")),
    "branding.updated": ("info", lambda p: "Branding settings updated"),
    "user.approved": ("info", _summary_user_status("approved")),
    "user.reactivated": ("info", _summary_user_status("reactivated")),
    "rbac.access_request.approved": ("info", _summary_access_request("approved")),
    "rbac.access_request.withdrawn": ("info", _summary_access_request("withdrawn")),
    "rbac.access_request.routed": (
        "info", _summary_access_request("pointed to the identity provider"),
    ),
    "rbac.access_request.fulfilled": (
        "info", _summary_access_request("fulfilled through the identity provider"),
    ),
    # Phase 9 — login / lifecycle events promoted to first-class.
    "user.logged_in": ("info", _summary_login),
    "rbac.workspace.created": ("info", _summary_workspace_lifecycle("created")),
    "rbac.workspace.updated": ("info", _summary_workspace_lifecycle("updated")),
    "workspace.request.submitted": ("info", _summary_workspace_request("submitted")),
    "workspace.request.resubmitted": ("info", _summary_workspace_request("resubmitted")),
    "workspace.request.approved": ("info", _summary_workspace_request("approved")),
    "workspace.request.sent_back": ("info", _summary_workspace_request("sent back with a question")),
    "workspace.request.declined": ("warning", _summary_workspace_request("declined")),
    "workspace.request.withdrawn": ("info", _summary_workspace_request("withdrawn")),
    "rbac.idp_link_request.created": ("info", _summary_idp_link_request("requested")),
    "rbac.idp_link_request.linked": ("info", _summary_idp_link_request("made")),
    "rbac.idp_link_request.declined": ("warning", _summary_idp_link_request("declined")),
    "rbac.idp_link_request.cancelled": ("info", _summary_idp_link_request("cancelled")),
    "workspace.data_request.submitted": ("info", _summary_data_request("submitted")),
    "workspace.data_request.started": ("info", _summary_data_request("started")),
    "workspace.data_request.connected": ("info", _summary_data_request("connected")),
    "workspace.data_request.declined": ("warning", _summary_data_request("declined")),
    "workspace.data_request.withdrawn": ("info", _summary_data_request("withdrawn")),
    "collaboration.discussion.asked": ("info", _summary_discussion("Asked")),
    "collaboration.discussion.answered": ("info", _summary_discussion("Accepted an answer to")),
    "collaboration.discussion.closed": ("info", _summary_discussion("Closed")),
    "collaboration.discussion.reopened": ("info", _summary_discussion("Reopened")),
    "collaboration.discussion.deleted": ("warning", _summary_discussion("Deleted")),
    "collaboration.discussion_message.deleted": (
        "warning", lambda p: f"Deleted a message in conversation {p.get('discussion_id') or '?'}",
    ),
    "identity.api_key.created": (
        "info", lambda p: f"API key {_api_key_label(p)} created",
    ),
    "identity.api_key.rotated": (
        "info", lambda p: (
            f"API key {_api_key_label(p)} created by "
            + ("renewing an expired one" if p.get("renewed") else "rotating another")
        ),
    ),
    "identity.api_key.updated": ("info", _summary_api_key_updated),
    "identity.service_account.created": ("info", _summary_service_account("created")),
    "identity.service_account.updated": ("info", _summary_service_account("edited")),
    "identity.service_account.enabled": ("info", _summary_service_account("enabled")),
    "identity.service_account.restored": ("info", _summary_service_account("restored")),
    "identity.service_account.manager_added": (
        "info", _summary_service_account_manager(added=True),
    ),
    "identity.service_account.org_read_revoked": (
        "info", _summary_service_account("no longer reads every workspace"),
    ),
    "identity.api_key.expiring": (
        "info", lambda p: f"API key {_api_key_label(p)} expires {p.get('expires_at') or 'soon'}",
    ),

    # ── SSO sign-in outcomes.
    # ``ref`` is the handle the stuck user was shown on the login page, so it
    # leads the summary: an admin pastes it into the filter and lands here.
    "user.sso_login_failed": ("warning", _summary_sso_failure),
    "user.sso_provisioned": ("info", _summary_sso_user("provisioned via")),
    "user.sso_linked": ("info", _summary_sso_user("linked to")),
    "user.sso_link_denied": ("warning", _summary_sso_denied),
    "user.sso_jit_blocked": ("warning", _summary_sso_denied),
    "user.sso_session_expired": (
        "info",
        lambda p: (
            f"SSO session expired for {p.get('user_id') or '?'} "
            f"({p.get('provider_slug') or 'sso'}"
            f"{_SSO_EXPIRY_REASONS.get(p.get('reason'), '')}) — "
            "re-authentication required"
        ),
    ),
    # Degraded-trust logins. Warning, not info: each one is a login the
    # platform could not cryptographically verify.
    # Why a session stopped renewing — context for the sign-in that
    # usually follows, not a failure in itself.
    "user.session_refused": ("info", _summary_session_refused),
    "user.password_fallback_session_ended": (
        "info",
        lambda p: (
            f"Password session opened while SSO was down ended for "
            f"{p.get('user_id') or '?'}"
            + (f" ({_FALLBACK_SESSION_ENDS[p['reason']]})"
               if p.get("reason") in _FALLBACK_SESSION_ENDS else "")
            + f" — back through {p.get('provider_slug') or 'single sign-on'}"
        ),
    ),
    # A session renewed past its daily re-authentication because its
    # identity provider was confirmed down: an exception to policy, so it
    # is a warning, recorded once per session rather than per renewal.
    "user.sso_reauth_deferred": (
        "warning",
        lambda p: (
            f"Kept {p.get('user_id') or '?'} signed in past the daily "
            f"re-authentication — {p.get('provider_slug') or 'their IdP'} is "
            "down (for up to one more day)"
        ),
    ),
    "user.sso_session_ended_upstream": ("info", _summary_session_ended_upstream),
    "user.sso_unsigned_accepted": (
        "warning",
        lambda p: (
            f"Accepted an UNSIGNED profile from "
            f"{p.get('provider_slug') or '?'} "
            f"(source {p.get('source') or '?'})"
        ),
    ),
    "user.sso_header_accepted": (
        "warning",
        lambda p: (
            f"Trusted a proxy-injected header from "
            f"{p.get('provider_slug') or '?'} "
            f"({p.get('source_key') or '?'})"
        ),
    ),
}


# ════════════════════════════════════════════════════════════════════
# Operations captured by the activity recorder (``event_version`` 2).
#
# These carry the canonical envelope (``services/activity/recorder.py``), so
# a summary reads the name the target had AT THE TIME from ``target_label``.
# ════════════════════════════════════════════════════════════════════

def _subject(p: dict) -> str:
    return p.get("target_label") or p.get("target_id") or "?"


def _detail(p: dict, key: str) -> Any:
    details = p.get("details")
    return details.get(key) if isinstance(details, dict) else None


def _envelope_summary(template: str) -> Callable[[dict], str]:
    """A summary that names the target: ``template`` holds one ``{}``."""
    def _build(p: dict) -> str:
        return template.format(_subject(p))
    return _build


def _commit_summary(template: str) -> Callable[[dict], str]:
    """A summary of a commit that moved a published graph (``versioning.main_activity``):
    ``template`` holds ``{changes}`` and one ``{}`` for the data source."""
    def _build(p: dict) -> str:
        counts = _detail(p, "changes")
        n = sum(int(v or 0) for v in counts.values()) if isinstance(counts, dict) else 0
        changes = f"{n:,} change" + ("" if n == 1 else "s")
        return template.replace("{changes}", changes).format(_subject(p))
    return _build


def _layer_summary(template: str) -> Callable[[dict], str]:
    """A change to a semantic layer (``api/v1/endpoints/ontologies._record_change``): ``template``
    holds one ``{}`` for the layer, named with the version it was at ("Finance v3"); a clone also
    says which layer it copies."""
    def _build(p: dict) -> str:
        version = _detail(p, "version")
        said = template.format(_subject(p) + (f" v{version}" if version is not None else ""))
        source = _detail(p, "fromName")
        return f"{said}, from {source} v{_detail(p, 'fromVersion') or '?'}" if source else said
    return _build


def _settings_summary(template: str) -> Callable[[dict], str]:
    """A save of settings (``services.settings.service``): ``template`` holds ``{keys}``, the
    settings it changed, and for a workspace's or a graph's one ``{}``, whose they are."""
    def _build(p: dict) -> str:
        changed = _detail(p, "to")
        keys = ", ".join(sorted(changed)) if isinstance(changed, dict) and changed else "nothing"
        return template.replace("{keys}", keys).format(_subject(p))
    return _build


def _published_summary(p: dict) -> str:
    """A publish, naming the first bulk property job it took to main and counting the rest
    (``details.propertyJobs``, ``property_job.audit_entry``): "Published 27,110 changes to Sales,
    including Rename owner → steward"."""
    said = _commit_summary("Published {changes} to {}")(p)
    jobs = _detail(p, "propertyJobs")
    listed = jobs.get("jobs") if isinstance(jobs, dict) else None
    first = listed[0] if isinstance(listed, list) and listed and isinstance(listed[0], dict) else None
    if first is None or not first.get("label"):
        return said
    total = jobs.get("total")
    more = max(0, (total if isinstance(total, int) else len(listed)) - 1)
    said += f", including {'part of ' if first.get('partial') else ''}{first['label']}"
    return said + (f" and {more:,} more bulk edit{'' if more == 1 else 's'}" if more else "")


def _summary_job_triggered(p: dict) -> str:
    source = _detail(p, "triggerSource")
    mode = {"onboarding": " (onboarding)", "api": " (via the API)"}.get(source or "", "")
    return f"Triggered aggregation of {_subject(p)}{mode}"


def _summary_refresh(p: dict) -> str:
    scope = _detail(p, "scope") or "auto"
    what = {
        "auto": "a refresh", "read-caches": "a cache refresh",
        "rollups": "a rollup rebuild", "full": "a full refresh",
        "clear": "a stale-marker clear",
    }.get(scope, f"a {scope} refresh")
    return f"Requested {what} of {_subject(p)}"


def _summary_native_query(p: dict) -> str:
    outcome = _detail(p, "outcome")
    if outcome in (None, "ok"):
        return f"Ran a native query on {_subject(p)}"
    return f"A native query on {_subject(p)} was not answered ({str(outcome).replace('_', ' ')})"


def _summary_ai_question(p: dict) -> str:
    persona = _detail(p, "persona")
    where = _subject(p)
    if persona == "help":
        return "Asked the assistant for help"
    return f"Asked the assistant about {where}" if where else "Asked the assistant a question"


def _summary_ai_admin(noun: str):
    def _summary(p: dict) -> str:
        action = _detail(p, "action") or "changed"
        name = _detail(p, "name")
        verb = {"created": "Added", "updated": "Changed", "deleted": "Removed",
                "tested": "Tested"}.get(str(action), "Changed")
        return f"{verb} the AI {noun} {name}" if name else f"{verb} an AI {noun}"
    return _summary


_WHO_MAY_CREATE = {
    "granters": "Anyone who lets people into a workspace",
    "everyone": "Anyone",
}


def _summary_sa_policy(p: dict) -> str:
    to = _detail(p, "to") or {}
    who = _WHO_MAY_CREATE.get(to.get("whoMayCreate"))
    if who is None:
        return "Only administrators of service accounts may create service accounts"
    team = ", managed by a team they're in" if to.get("requireTeamManager") else ""
    return f"{who} may create up to {to.get('perPersonLimit')} service accounts each{team}"


def _summary_flag(p: dict) -> str:
    key = _detail(p, "key") or _subject(p)
    value = _detail(p, "value")
    if isinstance(value, bool):           # a switch: "Turned Graph residency on"
        return f"Turned {_subject(p)} {'on' if value else 'off'}"
    return f"Feature '{key}' set to {json.dumps(value)}" if value is not None else f"Feature '{key}' changed"


def _bytes(n: Any) -> str:
    """Bytes in the binary units a FalkorDB master counts in; "size unknown" for none."""
    if not isinstance(n, (int, float)):
        return "size unknown"
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(value) < 1024:
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TiB"


def _summary_grace_started(p: dict) -> str:
    at, secs = str(_detail(p, "evictionsFrom") or "")[11:19], _detail(p, "graceSecs")
    if not (at and secs):
        return "Graph residency is on: evictions start after a grace period"
    return f"Graph residency is on: evictions may start at {at} UTC, after a {secs}-second grace period"


def _summary_turned_off(p: dict) -> str:
    n = _detail(p, "toBringBack") or 0
    if not n:
        return "Graph residency is off: no graph is out of FalkorDB"
    return (f"Graph residency is off: {n} graph{'s' if n != 1 else ''} out of FalkorDB "
            f"{'are' if n != 1 else 'is'} being brought back as memory allows")


#: Why the capacity loop evicted a graph, in words (``evicted_reason``).
_EVICTED_BECAUSE = {
    "idle_standard": "unread past the Standard idle time",
    "idle_coldline": "unread past the Coldline idle time",
    "pressure": "for memory",
    "load_stalled": "its load stalled",
}


def _summary_graph_evicted(p: dict) -> str:
    why = _EVICTED_BECAUSE.get(_detail(p, "reason"))
    return (f"Evicted versioned graph {_detail(p, 'graphId') or '?'} from FalkorDB master "
            f"{_detail(p, 'master') or '?'}{', ' + why if why else ''} "
            f"({_bytes(_detail(p, 'bytes'))})")


def _summary_graph_loaded(p: dict) -> str:
    secs = _detail(p, "secs")
    took = f" in {secs:,} s" if isinstance(secs, int) else ""
    return (f"Loaded versioned graph {_detail(p, 'graphId') or '?'} into FalkorDB master "
            f"{_detail(p, 'master') or '?'}{took} ({_bytes(_detail(p, 'bytes'))})")


def _and(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _summary_ds_details(p: dict) -> str:
    """Which of a source's details changed — never what they say."""
    fields = [f for f in ("description", "links", "tags") if f in (_detail(p, "fields") or ())]
    return f"Changed the {_and(fields) if fields else 'details'} of {_subject(p)}"


_STATUS_WORDS = {"certified": "Certified {s}", "in_review": "Marked {s} in review",
                 "deprecated": "Marked {s} deprecated", None: "Cleared the status of {s}"}


def _summary_ds_trust(p: dict) -> str:
    """A source's status and classification, as what happened: "Certified Ledger", "Marked
    Ledger deprecated and classified it as Confidential"."""
    s = _subject(p)
    status, classed = _detail(p, "trustStatus"), _detail(p, "classification")
    parts = []
    if isinstance(status, dict):
        parts.append(_STATUS_WORDS.get(status.get("to"), "Changed the status of {s}").format(s=s))
    if isinstance(classed, dict):
        to = classed.get("to")
        if parts:
            parts.append(f"classified it as {str(to).capitalize()}" if to else "cleared its classification")
        else:
            parts.append(f"Classified {s} as {str(to).capitalize()}" if to else f"Cleared the classification of {s}")
    if not parts:
        return f"Changed the status note of {s}" if _detail(p, "noteChanged") else f"Changed the status of {s}"
    return " and ".join(parts)


def _transfer_summary(leaving: str, arriving: str) -> Callable[[dict], str]:
    """A data-source transfer is recorded once in each workspace; the summary reads from the
    side it is filed under. ``leaving`` / ``arriving`` hold ``{s}`` (the source) and ``{ws}``
    (the other workspace)."""
    def _build(p: dict) -> str:
        from_side = bool(p.get("workspace_id")) and p.get("workspace_id") == _detail(p, "fromWorkspaceId")
        other = _detail(p, "toWorkspaceName" if from_side else "fromWorkspaceName") or "another workspace"
        return (leaving if from_side else arriving).format(s=_subject(p), ws=other)
    return _build


_EVENT_META.update({
    # ── operations: ingestion and aggregation, by a person
    "aggregation.job.triggered": ("info", _summary_job_triggered),
    "aggregation.job.resumed": ("info", _envelope_summary("Resumed aggregation of {}")),
    "aggregation.job.cancelled": ("warning", _envelope_summary("Cancelled aggregation of {}")),
    "aggregation.job.deleted": ("warning", _envelope_summary("Deleted an aggregation run of {}")),
    "aggregation.job.limits_changed": ("info", _envelope_summary("Changed the time limits of a running job on {}")),
    "aggregation.source.purged": ("warning", _envelope_summary("Purged the rollups of {}")),
    "aggregation.source.skipped": ("warning", _envelope_summary("Skipped aggregation for {}")),
    "aggregation.source.schedule_changed": ("info", _envelope_summary("Changed the aggregation schedule of {}")),
    "aggregation.source.refresh_requested": ("info", _summary_refresh),
    "aggregation.source.settings_changed": ("info", _envelope_summary("Changed freshness settings of {}")),
    "aggregation.provider.refresh_requested": ("info", _envelope_summary("Requested a refresh of every source on {}")),
    "aggregation.provider.hold_changed": ("warning", _envelope_summary("Changed the automation hold on {}")),
    "aggregation.fleet.refresh_requested": ("info", lambda p: "Requested a refresh of every data source"),
    "aggregation.reconcile.run_requested": ("info", lambda p: "Ran reconciliation now"),
    "aggregation.policy.updated": ("info", lambda p: "Changed the reconciliation policy"),
    "aggregation.settings.updated": ("info", lambda p: "Changed the fleet's aggregation defaults"),
    "stats.discovery.triggered": ("info", lambda p: (
        f"Ran asset discovery on {_subject(p)}" if p.get("target_id")
        else "Ran asset discovery on every provider"
    )),
    "stats.asset.refresh_requested": ("info", _envelope_summary("Refreshed the statistics of {}")),
    "stats.dlq.redriven": ("info", lambda p: "Re-sent a failed statistics message for another try"),
    "stats.dlq.deleted": ("warning", lambda p: "Deleted a failed statistics message"),
    "stats.admission.updated": ("info", _envelope_summary("Changed how fast statistics may query {}")),
    "aggregation.source.cache_refreshed": ("info", _envelope_summary("Dropped the cached reads of {}")),
    "aggregation.graph_store.limits_changed": (
        "warning", _envelope_summary("Changed the per-query limits of graph store node {}"),
    ),
    # ── data: onboarding, sources, providers, version control
    "workspace.data_source.added": ("info", _envelope_summary("Added data source {}")),
    "workspace.data_source.updated": ("info", _envelope_summary("Updated data source {}")),
    "workspace.data_source.removed": ("warning", _envelope_summary("Removed data source {}")),
    "workspace.data_source.restored": ("info", _envelope_summary("Restored data source {}")),
    "workspace.data_source.primary_set": ("info", _envelope_summary("Made {} the primary data source")),
    "workspace.data_source.projection_changed": ("info", _envelope_summary("Changed where {} keeps its rollups")),
    "workspace.data_source.native_query_run": ("info", _summary_native_query),
    "workspace.ai.question_asked": ("info", _summary_ai_question),
    "workspace.data_source.contacts_changed": (
        "info", lambda p: f"Changed the data contacts of data source {p.get('data_source_id') or '?'}",
    ),
    "workspace.data_source.metadata_changed": ("info", _summary_ds_details),
    "workspace.data_source.trust_changed": ("info", _summary_ds_trust),
    "workspace.data_source.moved": ("info", _transfer_summary(
        "Moved data source {s} to {ws}", "Moved data source {s} in from {ws}")),
    "workspace.data_source.move_undone": ("info", _transfer_summary(
        "Undid the move of {s}: it came back from {ws}", "Undid the move of {s}: it went back to {ws}")),
    "workspace.data_source.transfer_requested": ("info", _transfer_summary(
        "Asked {ws} to take data source {s}", "{ws} asked to move data source {s} here")),
    "workspace.data_source.transfer_declined": ("info", _transfer_summary(
        "{ws} declined data source {s}", "Declined data source {s} from {ws}")),
    # Explicitly info: "cancelled" would otherwise read as a warning.
    "workspace.data_source.transfer_cancelled": ("info", _transfer_summary(
        "Cancelled the request to move {s} to {ws}", "The request to move {s} here from {ws} was cancelled")),
    "workspace.data_source.transfer_expired": ("info", _transfer_summary(
        "The request to move {s} to {ws} expired unanswered",
        "The request to move {s} here from {ws} expired unanswered")),
    "workspace.versioning.enabled": ("info", _envelope_summary("Turned on version control for {}")),
    "workspace.versioning.retried": ("info", _envelope_summary("Retried turning on version control for {}")),
    "workspace.versioning.abandoned": ("warning", _envelope_summary("Abandoned turning on version control for {}")),
    "workspace.versioning.resynced": ("info", _envelope_summary("Re-synced the versioned graph of {}")),
    "workspace.versioning.published": ("info", _published_summary),
    "workspace.versioning.main_edited": ("info", _commit_summary("Changed the published data of {} ({changes})")),
    "workspace.versioning.ingested": ("info", _commit_summary("Imported {changes} into {}")),
    "workspace.versioning.synced": ("info", _commit_summary("Synced {changes} into {}")),
    "workspace.versioning.reverted": ("warning", _commit_summary("Reverted a published change to {} ({changes})")),
    "workspace.versioning.restored": ("warning", _commit_summary("Restored {} to an earlier version ({changes})")),
    "workspace.versioning.blank_created": ("info", _envelope_summary("Created a new versioned model, {}")),
    "workspace.versioning.duplicates_collapsed": ("warning", _envelope_summary("Collapsed duplicate copies in {}")),
    "workspace.versioning.review_decided": ("warning", _envelope_summary("Decided how to copy what {} held more than once")),
    "workspace.versioning.fork_created": ("info", _envelope_summary("Created fork {}")),
    "workspace.versioning.fork_deleted": ("warning", _envelope_summary("Deleted fork {}")),
    "workspace.versioning.fork_restored": ("info", _envelope_summary("Restored fork {}")),
    "workspace.versioning.fork_updated": ("info", _envelope_summary("Updated fork {} from its parent")),
    "workspace.versioning.frozen": ("warning", _envelope_summary("Paused editing of the versioned graph of {}")),
    "workspace.versioning.unfrozen": ("info", _envelope_summary("Resumed editing of the versioned graph of {}")),
    "workspace.versioning.drafts_policy_updated": ("info", _envelope_summary("Changed the drafts and reviews policy of {}")),
    "workspace.versioning.import_settings_updated": ("info", _envelope_summary("Changed the import settings of {}")),
    "workspace.versioning.settings_updated": ("info", _settings_summary("Changed the versioned-graph settings of {}: {keys}")),
    "workspace.versioning.graph_settings_updated": ("info", _settings_summary("Changed the settings of versioned graph {}: {keys}")),
    "workspace.versioning.draft_visibility_changed": ("info", _envelope_summary("Changed who can see a draft of {}")),
    "workspace.versioning.draft_transferred": ("info", _envelope_summary("Handed on a draft of {}")),
    "provider.connection.created": ("info", _envelope_summary("Registered provider {}")),
    "provider.connection.updated": ("info", _envelope_summary("Updated provider {}")),
    "provider.connection.deleted": ("warning", _envelope_summary("Deleted provider {}")),
    # ── content: semantic layers, which every view resolves through
    "ontology.layer.created": ("info", _layer_summary("Created semantic layer {}")),
    "ontology.layer.cloned": ("info", _layer_summary("Cloned semantic layer {}")),
    "ontology.layer.imported": ("info", _layer_summary("Imported semantic layer {}")),
    "ontology.layer.updated": ("info", _layer_summary("Changed semantic layer {}")),
    "ontology.layer.versioned": ("info", _layer_summary("Started a new version of semantic layer {}")),
    "ontology.layer.published": ("info", _layer_summary("Published semantic layer {}")),
    "ontology.layer.approved": ("info", _layer_summary("Approved semantic layer {} for everyone")),
    "ontology.layer.deleted": ("warning", _layer_summary("Deleted semantic layer {}")),
    "ontology.layer.restored": ("info", _layer_summary("Restored semantic layer {}")),
    # ── platform
    "platform.feature_flag.changed": ("info", _summary_flag),
    "platform.ai.connection_changed": ("warning", _summary_ai_admin("connection")),
    "platform.ai.settings_changed": ("warning", lambda p: "Changed the AI assistant's settings"),
    "platform.ai.knowledge_source_changed": ("info", _summary_ai_admin("knowledge source")),
    "platform.profiling_policy.updated": ("info", lambda p: "Changed profiling retention and alerting"),
    "platform.service_account_policy.updated": ("info", _summary_sa_policy),
    "platform.node_identity.updated": ("info", lambda p: "Changed the platform's node-identity default"),
    "platform.versioning.watermarks_reset": ("warning", lambda p: (
        "Reseeded every versioned graph on FalkorDB provider "
        f"{_detail(p, 'provider') or '?'} from Postgres"
    )),
    "platform.versioning.projection_moved": ("warning", lambda p: (
        f"Moved versioned graph {_detail(p, 'graphId') or '?'} to FalkorDB key "
        f"{(_detail(p, 'to') or {}).get('key', '?')}"
    )),
    "platform.versioning.projection_move_cancelled": ("info", lambda p: (
        f"Cancelled the move of versioned graph {_detail(p, 'graphId') or '?'} to FalkorDB key "
        f"{(_detail(p, 'to') or {}).get('key', '?')}"
    )),
    "platform.residency_policy.updated": ("info", lambda p: (
        "Changed the residency policy of versioned graphs"
    )),
    "platform.draft_retention.updated": ("warning", lambda p: (
        "Changed how long merged and abandoned drafts keep their changes"
    )),
    "platform.build_policy.updated": ("info", lambda p: (
        "Changed how new versions of versioned graphs are built"
    )),
    "platform.versioning.settings_updated": ("info", _settings_summary(
        "Changed the platform's versioned-graph settings: {keys}")),
    "platform.versioning.residency_changed": ("info", lambda p: (
        f"Set versioned graph {_detail(p, 'graphId') or '?'} to "
        f"{(_detail(p, 'to') or '?').capitalize()} residency"
    )),
    "platform.versioning.read_mode_changed": ("info", lambda p: (
        f"Set what readers of versioned graph {_detail(p, 'graphId') or '?'} get while a new "
        f"version lands: {_READ_MODE_LABEL.get(_detail(p, 'to'), 'the platform default')}"
    )),
    "platform.versioning.load_requested": ("info", lambda p: (
        f"Asked for versioned graph {_detail(p, 'graphId') or '?'} to be loaded into FalkorDB"
    )),
    "platform.versioning.projection_adopted": ("info", lambda p: (
        f"Adopted versioned graph {_detail(p, 'graphId') or '?'} from FalkorDB graph "
        f"{(_detail(p, 'from') or {}).get('key') or '?'} onto a platform key"
    )),
    # Graph residency's own: nobody did these, the capacity loop did (actor kind "system").
    "platform.residency.grace_started": ("info", _summary_grace_started),
    "platform.residency.evictions_allowed": ("info", lambda p: (
        "Graph residency's grace period is over: graphs may be evicted"
    )),
    "platform.residency.turned_off": ("info", _summary_turned_off),
    "platform.residency.reload_finished": ("info", lambda p: (
        "Graph residency is off, and every evicted graph is back in FalkorDB"
    )),
    "platform.versioning.graph_evicted": ("info", _summary_graph_evicted),
    "platform.versioning.graph_loaded": ("info", _summary_graph_loaded),
    "platform.activity.exported": ("info", lambda p: (
        f"Exported the activity of {_subject(p)} as CSV" if p.get("workspace_id")
        else "Exported platform activity as CSV"
    )),
    # Someone opened another person's activity in People analytics. Looking at a colleague's
    # day is activity too, and the person looked at may one day ask who did.
    "platform.people_activity.viewed": ("info", _envelope_summary("Looked at the activity of {}")),
})

#: The verb phrase each known event type is filed under in pickers and
#: legends — the summary without its particulars.
LABELS: dict[str, str] = {
    "aggregation.job.triggered": "Triggered aggregation",
    "aggregation.job.resumed": "Resumed aggregation",
    "aggregation.job.cancelled": "Cancelled aggregation",
    "aggregation.job.deleted": "Deleted an aggregation run",
    "aggregation.job.limits_changed": "Changed a job's time limits",
    "aggregation.source.purged": "Purged rollups",
    "aggregation.source.skipped": "Skipped aggregation",
    "aggregation.source.schedule_changed": "Changed an aggregation schedule",
    "aggregation.source.refresh_requested": "Refreshed a data source",
    "aggregation.source.settings_changed": "Changed freshness settings",
    "aggregation.provider.refresh_requested": "Refreshed a provider",
    "aggregation.provider.hold_changed": "Changed an automation hold",
    "aggregation.fleet.refresh_requested": "Refreshed every source",
    "aggregation.reconcile.run_requested": "Ran reconciliation",
    "aggregation.policy.updated": "Changed reconciliation policy",
    "aggregation.settings.updated": "Changed aggregation defaults",
    "stats.discovery.triggered": "Ran asset discovery",
    "stats.asset.refresh_requested": "Refreshed asset statistics",
    "stats.dlq.redriven": "Retried a failed statistics message",
    "stats.dlq.deleted": "Deleted a failed statistics message",
    "stats.admission.updated": "Changed statistics admission",
    "aggregation.source.cache_refreshed": "Dropped cached reads",
    "aggregation.graph_store.limits_changed": "Changed graph store limits",
    "workspace.data_source.added": "Added a data source",
    "workspace.data_source.updated": "Updated a data source",
    "workspace.data_source.removed": "Removed a data source",
    "workspace.data_source.restored": "Restored a data source",
    "workspace.data_source.primary_set": "Set the primary data source",
    "workspace.data_source.projection_changed": "Changed rollup placement",
    "workspace.data_source.native_query_run": "Ran a native query",
    "workspace.ai.question_asked": "Asked the AI assistant",
    "platform.ai.connection_changed": "Changed an AI connection",
    "platform.ai.settings_changed": "Changed AI settings",
    "platform.ai.knowledge_source_changed": "Changed an AI knowledge source",
    "workspace.data_source.contacts_changed": "Changed a data source's data contacts",
    "workspace.data_source.metadata_changed": "Changed a data source's details",
    "workspace.data_source.trust_changed": "Changed a data source's status",
    "workspace.data_source.moved": "Moved a data source",
    "workspace.data_source.move_undone": "Undid a data source move",
    "workspace.data_source.transfer_requested": "Requested a data source transfer",
    "workspace.data_source.transfer_declined": "Declined a data source transfer",
    "workspace.data_source.transfer_cancelled": "Cancelled a data source transfer",
    "workspace.data_source.transfer_expired": "A data source transfer expired",
    "workspace.datasource.moved": "Moved a data source",
    "workspace.versioning.enabled": "Turned on version control",
    "workspace.versioning.retried": "Retried version control",
    "workspace.versioning.abandoned": "Abandoned version control",
    "workspace.versioning.resynced": "Re-synced a versioned graph",
    "workspace.versioning.published": "Published changes",
    "workspace.versioning.main_edited": "Changed published data",
    "workspace.versioning.ingested": "Imported data",
    "workspace.versioning.synced": "Synced data",
    "workspace.versioning.reverted": "Reverted a published change",
    "workspace.versioning.restored": "Restored an earlier version",
    "workspace.versioning.blank_created": "Created a versioned model",
    "workspace.versioning.duplicates_collapsed": "Collapsed duplicates",
    "workspace.versioning.review_decided": "Decided an enablement review",
    "workspace.versioning.fork_created": "Created a fork",
    "workspace.versioning.fork_deleted": "Deleted a fork",
    "workspace.versioning.fork_restored": "Restored a fork",
    "workspace.versioning.fork_updated": "Updated a fork from its parent",
    "workspace.versioning.frozen": "Paused version control editing",
    "workspace.versioning.unfrozen": "Resumed version control editing",
    "workspace.versioning.drafts_policy_updated": "Changed the drafts and reviews policy",
    "workspace.versioning.import_settings_updated": "Changed the import settings",
    "workspace.versioning.settings_updated": "Changed a workspace's versioned-graph settings",
    "workspace.versioning.graph_settings_updated": "Changed a versioned graph's settings",
    "workspace.versioning.draft_visibility_changed": "Changed who can see a draft",
    "workspace.versioning.draft_transferred": "Handed on a draft",
    "provider.connection.created": "Registered a provider",
    "provider.connection.updated": "Updated a provider",
    "provider.connection.deleted": "Deleted a provider",
    "ontology.layer.created": "Created a semantic layer",
    "ontology.layer.cloned": "Cloned a semantic layer",
    "ontology.layer.imported": "Imported a semantic layer",
    "ontology.layer.updated": "Changed a semantic layer",
    "ontology.layer.versioned": "Started a new version of a semantic layer",
    "ontology.layer.published": "Published a semantic layer",
    "ontology.layer.approved": "Approved a semantic layer for everyone",
    "ontology.layer.deleted": "Deleted a semantic layer",
    "ontology.layer.restored": "Restored a semantic layer",
    "platform.feature_flag.changed": "Changed a feature flag",
    "platform.profiling_policy.updated": "Changed profiling policy",
    "platform.service_account_policy.updated": "Changed who may create service accounts",
    "platform.node_identity.updated": "Changed node identity",
    "platform.versioning.watermarks_reset": "Reseeded versioned graphs",
    "platform.versioning.projection_moved": "Moved a versioned graph projection",
    "platform.versioning.projection_move_cancelled": "Cancelled a versioned graph projection's move",
    "platform.residency_policy.updated": "Changed residency policy",
    "platform.draft_retention.updated": "Changed draft retention",
    "platform.build_policy.updated": "Changed new-version build settings",
    "platform.versioning.settings_updated": "Changed the platform's versioned-graph settings",
    "platform.versioning.residency_changed": "Changed a versioned graph's residency",
    "platform.versioning.read_mode_changed": "Changed what a versioned graph's readers get while it updates",
    "platform.versioning.load_requested": "Asked for a versioned graph's load",
    "platform.versioning.projection_adopted": "Adopted a versioned graph's projection",
    "platform.residency.grace_started": "Graph residency turned on",
    "platform.residency.evictions_allowed": "Graph residency's grace period ended",
    "platform.residency.turned_off": "Graph residency turned off",
    "platform.residency.reload_finished": "Every evicted graph brought back",
    "platform.versioning.graph_evicted": "Evicted a versioned graph from memory",
    "platform.versioning.graph_loaded": "Loaded a versioned graph into memory",
    "platform.activity.exported": "Exported activity",
    "platform.people_activity.viewed": "Looked at a person's activity",
    "rbac.group.member_added": "Added to a group",
    "rbac.group.member_removed": "Removed from a group",
    "rbac.group.created": "Created a group",
    "rbac.group.updated": "Updated a group",
    "rbac.group.deleted": "Deleted a group",
    "rbac.workspace.member_bound": "Granted workspace access",
    "rbac.workspace.member_revoked": "Revoked workspace access",
    "rbac.workspace.member_expiry_updated": "Changed access expiry",
    "rbac.workspace.member_joined": "Joined an open workspace",
    "rbac.workspace.access_expiring": "Told someone their access ends soon",
    "rbac.workspace.exception_retired": "Ended an exception the identity provider covers",
    "rbac.workspace.access_review_started": "Started an access review",
    "rbac.workspace.access_review_completed": "Completed an access review",
    "rbac.workspace.access_review_cancelled": "Cancelled an access review",
    "rbac.workspace.created": "Created a workspace",
    "rbac.workspace.updated": "Updated a workspace",
    "rbac.workspace.deleted": "Deleted a workspace",
    "rbac.view.grant_added": "Shared a view",
    "rbac.view.grant_updated": "Changed a view share",
    "rbac.view.grant_removed": "Unshared a view",
    "rbac.access_request.created": "Requested access",
    "rbac.access_request.approved": "Approved access",
    "rbac.access_request.denied": "Denied access",
    "rbac.access_request.withdrawn": "Withdrew an access request",
    "rbac.access_request.routed": "Pointed a request to the identity provider",
    "rbac.access_request.fulfilled": "Access arrived through the identity provider",
    "rbac.access_request.escalated": "Sent a waiting request to the Org Admins",
    "workspace.request.submitted": "Requested a workspace",
    "workspace.request.resubmitted": "Resubmitted a workspace request",
    "workspace.request.approved": "Approved a workspace request",
    "workspace.request.sent_back": "Sent a workspace request back",
    "workspace.request.declined": "Declined a workspace request",
    "workspace.request.withdrawn": "Withdrew a workspace request",
    "rbac.idp_link_request.created": "Asked to link a group to the identity provider",
    "rbac.idp_link_request.linked": "Linked a group to the identity provider",
    "rbac.idp_link_request.declined": "Declined linking a group to the identity provider",
    "rbac.idp_link_request.cancelled": "Cancelled a group's identity-provider link request",
    "workspace.data_request.submitted": "Asked for data",
    "workspace.data_request.started": "Started connecting requested data",
    "workspace.data_request.connected": "Connected requested data",
    "workspace.data_request.declined": "Declined a data request",
    "workspace.data_request.withdrawn": "Withdrew a data request",
    "collaboration.discussion.asked": "Asked a question",
    "collaboration.discussion.answered": "Accepted an answer",
    "collaboration.discussion.closed": "Closed a question",
    "collaboration.discussion.reopened": "Reopened a question",
    "collaboration.discussion.deleted": "Deleted a question",
    "collaboration.discussion_message.deleted": "Deleted a message in a conversation",
    "rbac.role.created": "Created a role",
    "rbac.role.updated": "Changed a role",
    "rbac.role.deleted": "Deleted a role",
    "user.logged_in": "Signed in",
    "user.logged_out": "Signed out",
    "user.login_failed": "Failed sign-in",
    "user.sso_login_failed": "Failed SSO sign-in",
    "user.sso_reauth_deferred": "Kept signed in through an SSO outage",
    "user.password_fallback_session_ended": "Emergency password session ended",
    "user.system_account_changed": "Changed a break-glass account",
    "auth.config.password_fallback_opened": "Opened emergency password access",
    "auth.config.password_fallback_extended": "Extended emergency password access",
    "auth.config.password_fallback_closed": "Closed emergency password access",
    "auth.config.password_fallback_expired": "Emergency password access lapsed",
    "idp.outage.detected": "SSO connection went down",
    "idp.outage.resolved": "SSO connection came back",
    "user.role_changed": "Changed a global role",
    "user.approved": "Approved an account",
    "user.suspended": "Suspended an account",
    "user.reactivated": "Reactivated an account",
    "user.access_denied": "Was refused access",
    "identity.api_key.created": "Created an API key",
    "identity.api_key.rotated": "Rotated an API key",
    "identity.api_key.updated": "Edited an API key",
    "identity.api_key.revoked": "Revoked an API key",
    "identity.api_key.expiring": "Reminded of an expiring API key",
    "identity.api_key.rejected": "Refused an API key",
    "identity.api_key.misuse": "Refused a misused API key",
    "identity.service_account.created": "Created a service account",
    "identity.service_account.updated": "Edited a service account",
    "identity.service_account.disabled": "Disabled a service account",
    "identity.service_account.enabled": "Enabled a service account",
    "identity.service_account.deleted": "Deleted a service account",
    "identity.service_account.restored": "Restored a service account",
    "identity.service_account.purged": "Purged a deleted service account",
    "identity.service_account.manager_added": "Appointed a service account's manager",
    "identity.service_account.manager_removed": "Removed a service account's manager",
    "identity.service_account.org_read_granted": "Let a service account read every workspace",
    "identity.service_account.org_read_revoked": "Stopped a service account reading every workspace",
    "visualization.view.created": "Created a view",
    "visualization.view.deleted": "Deleted a view",
    "visualization.view.admin_viewed": "Opened a private view as an admin",
    "visualization.layout_template.created": "Created a layout template",
    "visualization.layout_template.updated": "Edited a layout template",
    "visualization.layout_template.deleted": "Deleted a layout template",
    "visualization.layout_template.restored": "Restored a layout template",
    "visualization.layout_template.version_restored": "Restored an earlier version of a layout template",
    "visualization.layout_template.featured": "Featured a layout template",
    "visualization.layout_template.unfeatured": "Stopped featuring a layout template",
    "visualization.layout_template.promotion_requested": "Asked for a layout template to be offered to everyone",
    "visualization.layout_template.promotion_withdrawn": "Withdrew a request to offer a layout template to everyone",
    "visualization.layout_template.promotion_approved": "Offered a layout template to everyone",
    "visualization.layout_template.promotion_declined": "Declined to offer a layout template to everyone",
    "visualization.layout_template.hidden": "Hid a built-in layout template",
    "visualization.layout_template.shown": "Showed a built-in layout template",
    "visualization.layout_template.grant_added": "Shared a layout template",
    "visualization.layout_template.grant_updated": "Changed a layout template share",
    "visualization.layout_template.grant_removed": "Unshared a layout template",
    "branding.updated": "Changed branding",
}


# ════════════════════════════════════════════════════════════════════
# Classification — what an event IS in the activity ledger.
# ════════════════════════════════════════════════════════════════════

#: Bump whenever a rule below changes what an event projects to. The relay
#: re-projects every row recorded under an older version, in the background.
PROJECTION_VERSION = 1

#: Exactly six, in a fixed order. Each owns a chart slot: the palette has six
#: and colour follows the entity, so a seventh would not be a new colour to a
#: reader with a colour-vision deficiency — it would be one already on screen.
CATEGORIES: tuple[str, ...] = (
    "operations", "access", "identity", "data", "content", "platform",
)

AUDIENCE_PLATFORM = "platform"
AUDIENCE_WORKSPACE = "workspace"

#: Event-type prefix → category; the longest matching prefix wins.
_CATEGORY_RULES: tuple[tuple[str, str], ...] = tuple(sorted((
    ("aggregation.", "operations"),
    ("stats.", "operations"),
    ("rbac.", "access"),
    # A workspace's own lifecycle is the shape of the estate, not access to it.
    ("rbac.workspace.created", "data"),
    ("rbac.workspace.updated", "data"),
    ("rbac.workspace.deleted", "data"),
    ("user.", "identity"),
    ("auth.", "identity"),
    ("idp.", "identity"),
    ("sso.", "identity"),
    ("identity.", "identity"),
    ("workspace.", "data"),
    ("provider.", "data"),
    ("ontology.", "content"),
    # Questions and conversations about views and data sources: auditor-only.
    ("collaboration.", "content"),
    ("visualization.", "content"),
    ("view.", "content"),
    ("branding.", "platform"),
    ("platform.", "platform"),
), key=lambda rule: -len(rule[0])))

#: What a workspace admin may read about THEIR workspace. An allow-list on
#: purpose: an event type nobody has looked at stays auditor-only.
#:
#: Excluded by design: identity, SSO, global RBAC (roles, groups, mappings),
#: providers and platform settings, which are not any one workspace's — and
#: ``visualization.view.*``, which the workspace's Views tab already shows
#: and which includes an admin opening a PRIVATE view (auditor-only).
_WORKSPACE_PREFIXES: tuple[str, ...] = (
    "rbac.workspace.member_bound",
    "rbac.workspace.member_revoked",
    "rbac.workspace.member_expiry_updated",
    "rbac.workspace.member_joined",
    "rbac.workspace.exception_retired",
    "rbac.workspace.access_expiring",
    "rbac.workspace.access_review_",
    "rbac.workspace.updated",
    "rbac.workspace.roles_cascaded",
    # Safe: a workspace admin already reaches every view in their workspace.
    "rbac.view.grant_",
    "aggregation.job.",
    "aggregation.source.",
    "workspace.data_source.",
    # Who asked the assistant about this workspace's data (never what they asked).
    "workspace.ai.",
    "workspace.datasource.moved",
    "workspace.versioning.",
    # Every reader of the workspace already sees its data requests.
    "workspace.data_request.",
)

#: What a data source's history shows everyone who can read the source
#: (``GET …/data-sources/{ds}/activity/events``): changes to the source itself. An
#: allow-list on purpose, like the one above — and narrower: no operations, no queries
#: anyone ran, nothing about access.
SOURCE_HISTORY_TYPES: tuple[str, ...] = (
    "workspace.data_source.added",
    "workspace.data_source.updated",
    "workspace.data_source.removed",
    "workspace.data_source.restored",
    "workspace.data_source.primary_set",
    "workspace.data_source.projection_changed",
    "workspace.data_source.contacts_changed",
    "workspace.data_source.moved",
    "workspace.data_source.move_undone",
    "workspace.data_source.metadata_changed",
    "workspace.data_source.trust_changed",
    "workspace.datasource.moved",
    "workspace.data_request.connected",
    "workspace.versioning.enabled",
)

#: Payload keys that name who acted, in the order they are trusted. Payloads
#: grew these one emitter at a time; reading only the first three left the
#: actor blank on approvals, suspensions, resets and invites.
_ACTOR_KEYS: tuple[str, ...] = (
    "actor_id", "changed_by", "granted_by", "approved_by", "rejected_by",
    "suspended_by", "reactivated_by", "reset_by", "generated_by",
    "created_by", "updated_by", "revoked_by", "extended_by",
    "regenerated_by", "invited_by", "merged_by", "closed_by", "actor",
)

#: Event types that name their actor under keys of their own, in the order
#: they are trusted: a request for a service account is the account's, made
#: by whoever asked for it.
_ACTOR_KEY_BY_TYPE: dict[str, tuple[str, ...]] = {
    "rbac.access_request.created": ("requested_by", "requester_id"),
}

#: Events a person does to THEMSELVES: with no explicit actor, it is them.
_SELF_ACTED = frozenset({
    "user.logged_in", "user.logged_out", "user.password_changed",
    "user.password_reset_requested", "user.password_reset_completed",
    "user.sessions_revoked_by_self", "user.identity.linked",
    "user.identity.unlinked", "user.sso_linked", "user.sso_provisioned",
    "user.created", "user.created_via_invite", "user.invite_redeemed_via_sso",
    "user.access_denied", "user.identity_updated",
    # Granted by an admin's reset token, but switched on by redeeming it.
    "user.local_login_enabled",
})

#: Sign-in attempts by someone who had not (yet) proven who they are. The
#: event names who they CLAIMED to be, as its subject — never as its actor.
_UNAUTHENTICATED = frozenset({
    "user.login_failed", "user.sso_login_failed", "user.sso_link_denied",
    "user.sso_jit_blocked", "user.sso_unsigned_accepted",
    "user.sso_header_accepted",
    # Whoever presented the key: it was refused, so not proven to be its owner.
    "identity.api_key.rejected", "identity.api_key.misuse",
})

#: Callers that are a service rather than a person.
_SERVICE_ACTORS = frozenset({"internal", "script", "connector", "system", "scheduler"})

_FAILURE_TYPES = frozenset({
    "user.login_failed", "user.sso_login_failed", "user.sso_link_denied",
    "user.sso_jit_blocked", "user.session_refused",
    "identity.api_key.rejected", "identity.api_key.misuse",
})
_DENIED_TYPES = frozenset({"user.access_denied"})
#: A native query refused by the guard or the engine's read-only check —
#: the attempts an administrator filters for — as opposed to one that
#: failed to answer.
_NATIVE_REFUSALS = frozenset({"native_query_refused", "native_query_write_refused"})

#: Verbs that undo or destroy, for event types with no catalogue severity.
_WARNING_VERBS = (
    "deleted", "removed", "revoked", "purged", "cancelled", "abandoned",
    "suspended", "rejected", "denied", "skipped",
)

#: Longest a denormalised label is kept.
_LABEL_CHARS = 200

#: Recorder-written events (see ``recorder.ENVELOPE_VERSION``).
_ENVELOPE_VERSION = 2


def label_of(event_type: str) -> str:
    """The verb phrase ``event_type`` is filed under, for any type.

    Unlisted types read as entity and verb — ``idp.provider.published`` as
    "Provider published", ``user.invite_extended`` as "Invite extended" — so a
    type added without a label still reads as words, not a dotted code.
    """
    known = LABELS.get(event_type)
    if known:
        return known
    parts = event_type.split(".")
    words = " ".join(parts[-2:] if len(parts) > 2 else parts[-1:]).replace("_", " ").strip()
    return words[:1].upper() + words[1:] if words else event_type


def category_of(event_type: str) -> str:
    for prefix, category in _CATEGORY_RULES:
        if event_type.startswith(prefix):
            return category
    return "platform"


def severity_of(event_type: str) -> str:
    meta = _EVENT_META.get(event_type)
    if meta is not None:
        return meta[0]
    return "warning" if event_type.endswith(_WARNING_VERBS) else "info"


def summarize(event_type: str, payload: dict) -> tuple[str, str]:
    """``(severity, one-line summary)``; never raises."""
    meta = _EVENT_META.get(event_type)
    if meta is None:
        return severity_of(event_type), label_of(event_type)
    severity, build = meta
    try:
        return severity, build(payload)
    except Exception:  # noqa: BLE001 — a bad payload costs the sentence, not the row
        return severity, label_of(event_type)


def _str(value: Any, limit: int = 256) -> Optional[str]:
    """A payload scalar as a column value. Cleaned like a stated reason: a
    payload is whatever its emitter put there, and a projected column is
    rendered to people and filtered on."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    return clean_text(str(value), limit)


def _actor(event_type: str, p: dict) -> Optional[str]:
    for key in _ACTOR_KEY_BY_TYPE.get(event_type, ()):
        found = _str(p.get(key), 128)
        if found:
            return found
    for key in _ACTOR_KEYS:
        found = _str(p.get(key), 128)
        if found:
            return found
    if event_type in _SELF_ACTED:
        return _str(p.get("user_id"), 128)
    return None


def _subject_user(event_type: str, p: dict) -> Optional[str]:
    """The person an event is ABOUT, when it is about one."""
    if p.get("subject_type") == "user":
        return _str(p.get("subject_id"), 128)
    if event_type.startswith(("rbac.access_request.", "workspace.request.", "workspace.data_request.")):
        return _str(p.get("requester_id"), 128)
    return _str(p.get("user_id") or p.get("target_user_id"), 128)


def _legacy_target(
    event_type: str, p: dict, aggregate_type: Optional[str], aggregate_id: Optional[str],
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """``(type, id, label)`` for events written before the envelope."""
    if event_type.startswith("rbac.group."):
        return "group", _str(p.get("group_id")), _str(p.get("group_name") or p.get("name"))
    if event_type.startswith("rbac.workspace."):
        return "workspace", _str(p.get("workspace_id")), _str(p.get("name"))
    if event_type.startswith("rbac.view."):
        return "view", _str(p.get("view_id")), None
    if event_type.startswith("rbac.access_request."):
        return _str(p.get("target_type")), _str(p.get("target_id")), None
    if event_type.startswith("rbac.role."):
        name = _str(p.get("name") or p.get("role_name"))
        return "role", _str(p.get("role_id")) or name, name
    if event_type.startswith("rbac.permission."):
        return "permission", _str(p.get("id")), _str(p.get("id"))
    if event_type.startswith("rbac.sso_mapping."):
        group = _str(p.get("idp_group"))
        return "idp_group_mapping", _str(p.get("mapping_id")) or group, group
    if event_type.startswith("idp."):
        return "idp", _str(p.get("provider_id")) or _str(aggregate_id), _str(p.get("slug"))
    if event_type.startswith("sso.backchannel_host"):
        host = _str(p.get("host"))
        return "backchannel_host", host, host
    if event_type.startswith("identity.api_key."):
        return "api_key", _str(p.get("key_id")), _str(p.get("key_name"))
    if event_type.startswith("identity.service_account."):
        return "service_account", _str(p.get("user_id")), _str(p.get("name"))
    if event_type == "workspace.datasource.moved":
        return "data_source", _str(p.get("data_source_id")), None
    if event_type.startswith("visualization.view."):
        return "view", _str(aggregate_id) or _str(p.get("viewId") or p.get("view_id")), None
    if event_type.startswith("user."):
        return "user", _str(p.get("user_id")), _str(p.get("email"))
    if event_type.startswith("auth."):
        return "auth_config", None, None
    if event_type.startswith("branding."):
        return "branding", None, None
    return _str(aggregate_type), _str(aggregate_id), None


def _workspace_of(event_type: str, p: dict) -> Optional[str]:
    if event_type == "workspace.datasource.moved":
        # One workspace column for an event that touches two: it is filed
        # under where the source went, which is where it now lives.
        return _str(p.get("to_workspace_id"))
    if event_type.startswith("rbac.access_request."):
        return _str(p.get("target_id")) if p.get("target_type") == "workspace" else None
    return _str(p.get("workspace_id") or p.get("workspaceId"))


def _audience(event_type: str, p: dict, workspace_id: Optional[str]) -> str:
    if not workspace_id:
        return AUDIENCE_PLATFORM
    if event_type.startswith("rbac.access_request."):
        return AUDIENCE_WORKSPACE
    if event_type.startswith(_WORKSPACE_PREFIXES):
        return AUDIENCE_WORKSPACE
    return AUDIENCE_PLATFORM


def project(
    *,
    event_type: str,
    payload: Any,
    event_version: Optional[int] = 1,
    aggregate_type: Optional[str] = None,
    aggregate_id: Optional[str] = None,
) -> dict[str, Any]:
    """The ledger columns for one event. Pure, and never raises."""
    try:
        return _project(
            event_type=event_type, payload=payload, event_version=event_version,
            aggregate_type=aggregate_type, aggregate_id=aggregate_id,
        )
    except Exception:  # noqa: BLE001 — a bad event must not stop the relay
        return fallback_projection(event_type)


def fallback_projection(event_type: str) -> dict[str, Any]:
    """What an event projects to when its payload cannot be read."""
    return {
        "category": category_of(event_type),
        "audience": AUDIENCE_PLATFORM,
        "severity": severity_of(event_type),
        "outcome": _outcome(event_type),
        "actor_id": None, "actor_kind": "system", "subject_id": None,
        "target_type": None, "target_id": None, "target_label": None,
        "workspace_id": None, "data_source_id": None,
        "stated_reason": None, "correlation_id": None, "api_key_id": None,
        "projection_version": PROJECTION_VERSION,
    }


def _outcome(event_type: str, p: Optional[dict] = None) -> str:
    if event_type in _DENIED_TYPES:
        return "denied"
    if event_type in _FAILURE_TYPES:
        return "failure"
    if event_type == "workspace.data_source.native_query_run" and p is not None:
        ran = _detail(p, "outcome")
        if ran in _NATIVE_REFUSALS:
            return "denied"
        if ran not in (None, "ok"):
            return "failure"
    return "success"


def _project(
    *,
    event_type: str,
    payload: Any,
    event_version: Optional[int],
    aggregate_type: Optional[str],
    aggregate_id: Optional[str],
) -> dict[str, Any]:
    if isinstance(payload, str):
        payload = json.loads(payload) if payload else {}
    p: dict = payload if isinstance(payload, dict) else {}

    if (event_version or 1) >= _ENVELOPE_VERSION:
        target_type = _str(p.get("target_type"))
        target_id = _str(p.get("target_id"))
        target_label = _str(p.get("target_label"), _LABEL_CHARS)
        workspace_id = _str(p.get("workspace_id"))
    else:
        target_type, target_id, target_label = _legacy_target(
            event_type, p, aggregate_type, aggregate_id,
        )
        workspace_id = _workspace_of(event_type, p)

    actor_id = None if event_type in _UNAUTHENTICATED else _actor(event_type, p)
    if not actor_id:
        actor_kind = "anonymous" if event_type in _UNAUTHENTICATED else "system"
    elif actor_id in _SERVICE_ACTORS or is_service_account(actor_id):
        actor_kind = "service"
    else:
        actor_kind = "user"

    return {
        "category": category_of(event_type),
        "audience": _audience(event_type, p, workspace_id),
        "severity": severity_of(event_type),
        "outcome": _outcome(event_type, p),
        "actor_id": actor_id,
        "actor_kind": actor_kind,
        "subject_id": _subject_user(event_type, p),
        "target_type": target_type,
        "target_id": target_id,
        "target_label": (target_label or None) and target_label[:_LABEL_CHARS],
        "workspace_id": workspace_id,
        "data_source_id": _str(p.get("data_source_id") or p.get("dataSourceId")),
        "stated_reason": clean_reason(p.get(STATED_REASON_KEY)),
        "correlation_id": valid_correlation_id(_str(p.get(CORRELATION_KEY), 128)),
        "api_key_id": _str(p.get(API_KEY_KEY), 128),
        "projection_version": PROJECTION_VERSION,
    }


def catalogue_entries() -> list[dict[str, str]]:
    """Every event type this module knows, for filter pickers and legends."""
    types = sorted(set(_EVENT_META) | set(LABELS))
    return [
        {
            "type": t,
            "label": label_of(t),
            "category": category_of(t),
            "severity": severity_of(t),
            "workspaceVisible": t.startswith(_WORKSPACE_PREFIXES)
            or t.startswith("rbac.access_request."),
        }
        for t in types
    ]
