"""The default CONTENT of the feature registry — the prose an admin reads before flipping a switch.

Split out of ``db/seed_feature_registry.py`` (which keeps the DB machinery) for two reasons:

  * it is content, not persistence — the seeding procedure and the words being seeded are
    different concerns and change for different reasons;
  * it imports nothing but ``json``, so the drift guard (``tests/test_feature_wiring.py``)
    can hold it against the code with no database, no SQLAlchemy and no FastAPI — which is
    what lets that guard run as a cheap CI job instead of only inside the dev container.

WHAT LIVES HERE vs WHAT LIVES IN ``config/feature_wiring.py``
------------------------------------------------------------
Here: the PROSE. Name, description, admin hint, and the sentence that answers "what happens
if I turn this off?". All of it is admin-editable at runtime (``PATCH /features/definitions/
{key}``) — these are only the defaults a fresh database starts with.

There: the FACTS. Which routes refuse, which UI surfaces vanish, whether the flag is wired at
all. Not editable, because editing it would not change what the server does.

``implemented`` is deliberately ABSENT from every entry below. It used to be a hand-set boolean
here and an admin-tickable checkbox in the UI — a claim about the source tree owned by people
who cannot change the source tree — and it was wrong about four flags on the day it was
written. It is now derived from ``FEATURE_WIRING`` at seed time. There is no way to state it,
so there is no way to state it wrongly.
"""
import json
from typing import Any

# A category whose flags are all wired shows no "preview" chrome. This copy is the fallback for
# any category that still holds unwired flags — none do today, and the drift guard keeps it so.
DEFAULT_PREVIEW_LABEL = "Not yet wired"
DEFAULT_PREVIEW_FOOTER = (
    "Your settings here are saved. Full behaviour for this section will be enabled in a future update."
)


def option_ids(key: str) -> frozenset[str]:
    """The set of options a ``string[]`` flag GOVERNS — as opposed to the subset an admin has
    currently allowed.

    The distinction matters at the gate. ``allowedViewModes`` is an allow-list over the layouts it
    enumerates, not a universal whitelist over every string the views API will accept: the column
    is free text, and nothing stops a future layout (or a script) using a type this registry has
    never heard of. If the gate refused anything absent from the admin's selection, the first
    person to add a new layout to the product would find it 403ing until they remembered to add it
    here too — a trap that fires far away from its cause.

    So a type the flag does not enumerate is simply none of its business.
    """
    definition = next((d for d in SEED_DEFINITIONS if d["key"] == key), None)
    if not definition or not definition.get("options"):
        return frozenset()
    return frozenset(o["id"] for o in json.loads(definition["options"]))


#: What a USER is told when a flag stops them — as opposed to ``impact_when_off``, which is what
#: an ADMIN is told before flipping it. Two audiences, two sentences, but both are flag prose, so
#: they live together rather than in the gate module: a refusal must name the thing the person was
#: trying to do and who can restore it. "feature_disabled" alone tells nobody anything they can act on.
REFUSAL_MESSAGES: dict[str, str] = {
    "enterpriseViewPolicy":
        "Publishing views to everyone is turned off for this deployment. "
        "An administrator can change this under Admin \u2192 Features.",
    "versioningEnabled":
        "Version control is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "forksEnabled":
        "Forks are turned off for this deployment. "
        "An administrator can turn them on under Admin → Features.",
    "traceEnabled":
        "Lineage tracing is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "viewMembershipEnabled":
        "Narrow — showing a view's chosen entities and what they reach — is a preview that "
        "is turned off for this deployment. An administrator can turn it on under Admin → Features.",
    "searchViewsEnabled":
        "Subset views — a view of a search's matches inside another view — are a preview that "
        "is turned off for this deployment. An administrator can turn them on under Admin → Features.",
    "revisionViewerEnabled":
        "Opening the graph as it was at a past revision is a preview that is turned off for this "
        "deployment. An administrator can turn it on under Admin → Features.",
    "nativeQueryEnabled":
        "Running your own queries on a data source is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "aiAssistantEnabled":
        "The AI assistant is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "editModeEnabled":
        "Editing is turned off for this deployment, so views are read-only. "
        "An administrator can enable it under Admin → Features.",
    "signupEnabled":
        "Self-registration is turned off. Ask an administrator for an invitation.",
    "inviteLinksEnabled":
        "Invite links are turned off for this deployment. "
        "An administrator can enable them under Admin → Features, or create your account directly.",
    "workspaceDirectoryEnabled":
        "Find a workspace is turned off for this deployment. Ask a colleague for a link to the "
        "workspace, or an administrator can enable it under Admin → Features.",
    "playgroundEnabled":
        "The Playground is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "workspaceRequestsEnabled":
        "Requesting a workspace is turned off for this deployment. Requests already sent are kept. "
        "An administrator can enable it under Admin → Features.",
    "dataRequestsEnabled":
        "Asking for data is turned off for this deployment. Requests already sent are kept. "
        "An administrator can enable it under Admin → Features.",
    "conversationsEnabled":
        "Questions and conversations are turned off for this deployment; those already started are kept. "
        "An administrator can enable them under Admin → Features.",
    "dataSourceMetadataEnabled":
        "Data source details are turned off for this deployment, so they can't be changed. "
        "An administrator can enable them under Admin → Features.",
    "allowedViewModes":
        "That view type is not available in this deployment. "
        "An administrator chooses the available types under Admin → Features.",
    "layoutTemplatesEnabled":
        "Layout templates are turned off for this deployment. "
        "An administrator can enable them under Admin → Features.",
    "graphExportEnabled":
        "Exporting graph data is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "viewPortabilityEnabled":
        "View versions, import and export are a preview that is turned off for this deployment. "
        "An administrator can turn them on under Admin → Features.",
    "viewExportEnabled":
        "Exporting views to a file is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "viewImportEnabled":
        "Importing views from a file is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "blankModelsEnabled":
        "Building a lineage model from scratch is turned off for this deployment — lineage must "
        "come from a connected data source. An administrator can enable it under Admin → Features.",
    "semanticLayerEditMode":
        "Semantic layers are read-only for this deployment. Publishing, cloning and exporting "
        "still work. An administrator can enable editing under Admin → Features.",
    "semanticLayerNonAdminEditing":
        "Only administrators can change semantic layers in this deployment. "
        "An administrator can widen this under Admin → Features.",
    "semanticLayerCreation":
        "Creating new semantic layers is turned off for this deployment. Existing layers can "
        "still be changed and published. An administrator can enable it under Admin → Features.",
    "semanticLayerImportEnabled":
        "Importing semantic layers is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "semanticLayerExportEnabled":
        "Exporting semantic layers is turned off for this deployment. "
        "An administrator can enable it under Admin → Features.",
    "semanticLayerAutoSuggest":
        "Suggesting a semantic layer from the graph is turned off for this deployment. "
        "You can still choose a layer yourself.",
    "semanticLayerVersionHistory":
        "Semantic layer history is hidden for this deployment. Nothing has been deleted — an "
        "administrator can show it again under Admin → Features.",
}


def _category(
    id: str, label: str, icon: str, color: str, sort_order: int, *, preview: bool = False,
) -> dict[str, Any]:
    return {
        "id": id,
        "label": label,
        "icon": icon,
        "color": color,
        "sort_order": sort_order,
        "preview": preview,
        "preview_label": DEFAULT_PREVIEW_LABEL if preview else None,
        "preview_footer": DEFAULT_PREVIEW_FOOTER if preview else None,
    }


# Every category that holds a REAL flag is now preview=False — because every flag it holds is
# wired. The empty categories (integrations, analytics, ...) keep the preview chrome: they exist
# for flags that don't exist yet, and saying so is the honest thing.
SEED_CATEGORIES: list[dict[str, Any]] = [
    _category("editing", "Editing", "Pencil", "indigo", 0),
    _category("views", "View Modes", "LayoutTemplate", "violet", 1),
    _category("auth", "Authentication", "UserPlus", "emerald", 2),
    _category("lineage", "Lineage", "GitBranch", "amber", 3),
    _category("semantic_layers", "Semantic Layers", "Layers", "indigo", 4),
    _category("governance", "Data Governance", "Shield", "rose", 5),
    _category("notifications", "Notifications", "Bell", "slate", 6),
    _category("display", "Display & UI", "Palette", "blue", 6, preview=True),
    _category("security", "Security", "Shield", "rose", 7, preview=True),
    _category("integrations", "Integrations", "Plug", "sky", 8, preview=True),
    _category("analytics", "Analytics", "BarChart3", "teal", 9),
    _category("experimental", "Experimental", "FlaskConical", "fuchsia", 10, preview=True),
    _category("performance", "Performance", "Zap", "orange", 11, preview=True),
    _category("other", "Other", "LayoutTemplate", "slate", 99, preview=True),
]


SEED_DEFINITIONS: list[dict[str, Any]] = [
    # ── Analytics ──────────────────────────────────────────────────────────────
    {
        "key": "analyticsWorkspaceVisibility",
        "name": "Show every workspace in Analytics",
        "description": (
            "Let everyone see each workspace's name and figures in Analytics, including "
            "workspaces they are not a member of. Reporting only — it does not grant "
            "access to the workspace itself, and links into a workspace still appear "
            "only for people who can actually open it."
        ),
        "impact_when_off": (
            "Workspaces someone is not a member of appear as locked rows: counted in "
            "the platform totals, with their name and figures hidden. This matches how "
            "the rest of the product already scopes workspaces."
        ),
        "category_id": "analytics",
        "type": "boolean",
        # OFF by default: on, Analytics reports on workspaces the rest of the
        # product hides from that person. That is a reasonable choice for a
        # single-company deployment and a poor one anywhere else, so it is a
        # decision an operator makes rather than a default they inherit.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this on for a single-company deployment where workspace names are "
            "team names rather than secrets. It widens what Analytics REPORTS beyond "
            "what workspace permissions allow, so the change is recorded in the "
            "feature-change log. The alternative, if you want people to see everything "
            "everywhere, is to grant them the 'system:org-viewer' permission — that "
            "widens the whole product consistently instead of just this page."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "analyticsPrivacyMode",
        "name": "What everyone can see",
        "description": (
            "How much detail Analytics shows to people who are not administrators or "
            "auditors. Workspace access is never affected by this setting — that always "
            "follows the same permissions as the rest of the product."
        ),
        "impact_when_off": (
            "Not applicable — this is a choice between levels rather than a switch. If "
            "the value cannot be read, Analytics falls back to aggregate-only."
        ),
        "category_id": "analytics",
        "type": "string",
        # Internal-first: this platform is mostly deployed inside a single company,
        # where colleague names are already in the workspace member lists and hiding
        # them is friction that protects nobody. Operational health is the step
        # beyond, and is held back because "which sources are failing" is a map of
        # where the gaps are.
        "default_value": json.dumps("internal"),
        "options": json.dumps([
            {"id": "strict", "label": "Aggregate only"},
            {"id": "internal", "label": "Show colleagues"},
            {"id": "full", "label": "Show colleagues and operations"},
        ]),
        "help_url": None,
        "admin_hint": (
            "Aggregate only — counts and trends, nobody is ever named. Show colleagues "
            "— adds leaderboards and who built what; right for an internal deployment, "
            "though publishing per-person activity to all staff is a works-council "
            "question in parts of the EU. Show colleagues and operations — also adds "
            "access-request backlogs, invite acceptance and refresh failures. None of "
            "these reveal a workspace someone cannot already open."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "analyticsShowEmailAddresses",
        "name": "Let people contact each other from Analytics",
        "description": (
            "Show a colleague's email address beside their name in Analytics, so someone "
            "who finds the person behind a view or a busy workspace can reach out without "
            "hunting for them. Only where the person is attached to something the reader "
            "can already open \u2014 never on the platform-wide activity ranking."
        ),
        "impact_when_off": (
            "Names still appear (subject to the privacy level); addresses do not. The "
            "reader can still reach a view's author the way they always could \u2014 by "
            "opening the view, where the address has always been shown."
        ),
        "category_id": "analytics",
        "sort_order": 3,
        "type": "boolean",
        # OFF by default. Addresses are already reachable one page over, so this
        # is not the thing protecting them \u2014 but a ranked page that lists several
        # at once is a different artefact from a detail panel showing one, and an
        # operator should turn that on knowing their deployment, not inherit it.
        "default_value": json.dumps(False),
        "options": None,
        "deprecated": False,
    },
    {
        "key": "analyticsPublicEnabled",
        "name": "Analytics for everyone",
        "description": (
            "Open the Analytics section to every signed-in person, not just administrators "
            "and auditors. Everyone sees platform-wide growth and usage; workspaces they "
            "are not a member of stay locked, and no individual's activity is ever shown."
        ),
        "impact_when_off": (
            "Analytics disappears from the sidebar for everyone except administrators, "
            "auditors and organisation admins, and the server refuses their requests. "
            "Privileged users keep the full section either way — this switch only decides "
            "whether everyone else gets the redacted view."
        ),
        "category_id": "analytics",
        "type": "boolean",
        # OFF by default, and deliberately: this widens who can see how many people
        # use the platform and how many workspaces exist. That is a disclosure
        # decision an operator should make on purpose, not inherit from a default.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turning this on is a disclosure decision. Non-privileged people see aggregate "
            "growth and usage for the whole platform, plus full detail for workspaces they "
            "belong to. Names of other workspaces, their data sources, and every per-person "
            "leaderboard stay hidden no matter who is looking."
        ),
        "sort_order": 0,
        "deprecated": False,
    },

    # ── Editing ────────────────────────────────────────────────────────────────
    {
        "key": "editModeEnabled",
        "name": "Edit mode",
        "description": (
            "Let people change the data itself — editing entities and their properties in a draft "
            "of a view, then publishing the draft. A data source without version control stays "
            "read-only."
        ),
        "impact_when_off": (
            "Views become read-only. The edit controls disappear from the entity drawer and the "
            "canvas, and the server refuses any change to a node or edge. Nothing already saved "
            "is affected, and everyone can still read, filter and export."
        ),
        "category_id": "editing",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this off for a read-only deployment — a demo estate, or a production instance "
            "where lineage is owned upstream and must not be edited by hand."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    # ── View modes ─────────────────────────────────────────────────────────────
    {
        "key": "allowedViewModes",
        "name": "View modes",
        "description": (
            "Which layouts people can choose when they build a new view — Graph, Hierarchy, "
            "Context View, Layered Lineage."
        ),
        "impact_when_off": (
            "A layout you remove disappears from the View wizard and the server refuses to create "
            "a view in it. Views ALREADY built in that layout keep working and stay editable — the "
            "layout is withdrawn from new work, not deleted."
        ),
        "category_id": "views",
        "type": "string[]",
        "default_value": json.dumps(["graph", "hierarchy", "reference", "layered-lineage"]),
        "options": json.dumps([
            {"id": "graph", "label": "Graph"},
            {"id": "hierarchy", "label": "Hierarchy"},
            {"id": "reference", "label": "Context View"},
            {"id": "layered-lineage", "label": "Layered Lineage"},
        ]),
        "help_url": None,
        "admin_hint": (
            "Narrow this when you want everyone landing on the same kind of view. Clearing it "
            "entirely would leave nobody able to build anything, so at least one layout must stay on."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "layoutTemplatesEnabled",
        "name": "Layout templates",
        "description": (
            "A library of reusable layer layouts to start Context Views from — the built-ins, the "
            "organization's, each workspace's and people's own — shared with teams, versioned, "
            "and offered to the views built from them when they change."
        ),
        "impact_when_off": (
            "Templates leaves the sidebar, the Dashboard, search and the command palette; the View "
            "wizard offers only the layouts suggested by the data; Save as template and template "
            "updates disappear from views; and the server refuses every template request. Nothing "
            "is deleted: views built from a template keep their layers, and turning this back on "
            "brings every template, share, version and favorite back as it was."
        ),
        "category_id": "views",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn it off where every view's layers should be built by hand — or while your "
            "organization's templates are still being prepared."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    # ── Authentication ─────────────────────────────────────────────────────────
    {
        "key": "signupEnabled",
        "name": "Self-registration",
        "description": "Let anyone who reaches the login page create their own account.",
        "impact_when_off": (
            "Strangers cannot create accounts: the create-account link disappears and the server "
            "refuses registration. Invited users can still register, and existing users sign in "
            "as normal. This is the door to your instance — it stays shut unless you open it."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Leave this off unless your instance is deliberately public. Invitations are the "
            "normal way in, and they keep working either way."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "inviteLinksEnabled",
        "name": "Invite links",
        "description": "Let admins generate shareable signup links that carry a role and group assignments.",
        "impact_when_off": (
            "Admins can no longer create invite links, and every link already in circulation "
            "stops working immediately — including ones sent hours ago. Outstanding links stay "
            "visible so they can be reviewed and revoked, and turning this back on revives any "
            "that have not expired. Existing users sign in as normal."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "This is the other door, and it is independent of self-registration: leave "
            "self-registration off and this on to run an invite-only instance. Turning this "
            "off is a kill switch — use it when a link has leaked and you want every "
            "outstanding one dead at once."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "apiKeysEnabled",
        "name": "API keys",
        "description": (
            "Let people create API keys from their account, so scripts and services can read "
            "and change the views and data they can reach, acting as them. Each key can be "
            "limited to particular workspaces, views and data sources, and to reading only."
        ),
        "impact_when_off": (
            "Every API key stops working within half a minute, and nobody can create a new one. "
            "Keys are not deleted: people can still see and revoke theirs, and turning this back "
            "on brings back every key that has not expired or been revoked. Signing in with a "
            "browser is unaffected."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "This is the kill switch for every key at once — use it if keys are being misused "
            "and you need them all stopped while you look. To stop one person's keys, revoke "
            "them from Administration → API keys instead."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "apiKeyMaxLifetime",
        "name": "Longest an API key may live",
        "description": (
            "The most time any API key may stay valid, counted from when it was created. "
            "People choose their key's expiry within this."
        ),
        "impact_when_off": (
            "This is a ceiling, not a switch. Lowering it also shortens keys that already "
            "exist: a key older than the new maximum stops working at once, and its owner "
            "has to create a new one. 'No maximum' lets people create keys that never expire."
        ),
        "category_id": "auth",
        "type": "string",
        "default_value": json.dumps("none"),
        "options": json.dumps([
            {"id": "none", "label": "No maximum"},
            {"id": "365", "label": "1 year"},
            {"id": "180", "label": "180 days"},
            {"id": "90", "label": "90 days"},
            {"id": "30", "label": "30 days"},
        ]),
        "help_url": None,
        "admin_hint": (
            "Keys that never expire are the ones still working long after the person who made "
            "them has forgotten them. If your organisation rotates credentials on a schedule, "
            "set this to match it."
        ),
        "sort_order": 3,
        "deprecated": False,
    },
    {
        "key": "apiKeySsoSignInWindow",
        "name": "Pause keys of people who stop signing in",
        "description": (
            "For people who sign in through your identity provider: their API keys pause when "
            "they have not signed in through it for this long, and resume the next time they "
            "do. This is how someone who has left — and so can no longer sign in — stops "
            "having working keys."
        ),
        "impact_when_off": (
            "With 'Never pause', a person removed from your identity provider keeps working "
            "API keys until an administrator suspends their account or revokes the keys: the "
            "platform only learns they have gone when they next try to sign in. A shorter "
            "window stops a leaver's keys sooner, and asks everyone else to sign in a little "
            "more often."
        ),
        "category_id": "auth",
        "type": "string",
        "default_value": json.dumps("30"),
        "options": json.dumps([
            {"id": "14", "label": "After 14 days"},
            {"id": "30", "label": "After 30 days"},
            {"id": "90", "label": "After 90 days"},
            {"id": "off", "label": "Never pause"},
        ]),
        "help_url": None,
        "admin_hint": (
            "Keep this on unless your identity provider also deprovisions people here directly. "
            "People who sign in with a password are not affected: suspending their account "
            "stops their keys at once."
        ),
        "sort_order": 4,
        "deprecated": False,
    },
    {
        "key": "apiKeySsoRoundTripStepUp",
        "name": "Accept a fresh sign-in round trip for API keys",
        "description": (
            "Creating or rotating an API key asks the person to confirm it's them. Through an "
            "identity provider, that means a sign-in the provider proves happened in the last 15 "
            "minutes — which OIDC and SAML connections report — or, through an Enterprise "
            "gateway, the gateway confirming the company session. Portal connections can do "
            "neither; with this on, a sign-in through one in the last 15 minutes is accepted "
            "instead."
        ),
        "impact_when_off": (
            "People whose sign-in goes through a portal connection can't create or rotate API "
            "keys; they can still use and revoke the keys they have. People on OIDC, SAML or "
            "Enterprise gateway connections, and people who sign in with a password, are not "
            "affected."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Off is the safer choice: a provider that signs someone back in silently from a "
            "session it still holds proves nothing about who is at the keyboard, so on an "
            "unlocked machine anyone could mint a key. Turn it on only if your gateway or "
            "portal users need keys and you accept that."
        ),
        "sort_order": 5,
        "deprecated": False,
    },
    {
        "key": "serviceAccountUnmanagedGrace",
        "name": "Keep a service account's keys working after its last manager goes",
        "description": (
            "A service account's API keys work while someone in good standing manages it. When "
            "its last manager goes — suspended, removed, or no longer signing in — its keys keep "
            "working for this long, so whatever uses them keeps running while an administrator "
            "appoints a successor. Administrators are told at once, and again three days before "
            "the keys pause."
        ),
        "impact_when_off": (
            "With 'Pause at once', an integration stops as soon as its service account has no "
            "manager left, until an administrator appoints one. A longer period keeps it running "
            "longer while nobody answers for it."
        ),
        "category_id": "auth",
        "type": "string",
        "default_value": json.dumps("14"),
        "options": json.dumps([
            {"id": "0", "label": "Pause at once"},
            {"id": "7", "label": "For 7 days"},
            {"id": "14", "label": "For 14 days"},
            {"id": "30", "label": "For 30 days"},
        ]),
        "help_url": None,
        "admin_hint": (
            "Teams as managers, and handing over when someone leaves, keep most accounts from ever "
            "reaching this. The period is the safety net for a leaver nobody handed over — someone "
            "removed only in your identity provider, say."
        ),
        "sort_order": 7,
        "deprecated": False,
    },
    {
        "key": "workspaceDirectoryEnabled",
        "name": "Find a workspace",
        "description": (
            "Let everyone who can sign in browse the organization's workspaces — what each is "
            "for, who answers requests and how access works — and ask to join one."
        ),
        "impact_when_off": (
            "The Find a workspace tab disappears and the server refuses the directory. People "
            "can still ask to join a workspace from a link someone shares with them, and "
            "approvers still answer every request. Nothing is deleted."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "On, every workspace's name and description is visible to everyone who can sign in, "
            "except the workspaces whose admins hide them in their access settings. Leave it off "
            "if the names of workspaces are themselves sensitive."
        ),
        "sort_order": 6,
        "deprecated": False,
    },
    {
        "key": "playgroundEnabled",
        "name": "Playground",
        "description": (
            "One shared sandbox workspace that anyone who can sign in may join, to build their "
            "own graphs from blank and try views out — without access to any team's workspace "
            "or its data."
        ),
        "impact_when_off": (
            "Try the Playground disappears and the server refuses joining it and starting new "
            "graphs in it. People already in it keep their graphs and views, which stay in the "
            "workspace; nothing is deleted."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "On, everyone who can sign in may join the Playground and create graphs on its "
            "sandbox provider, up to the quota you set. Give it a provider of its own, kept apart "
            "from production, before turning this on. It needs Version control and Build lineage "
            "from scratch, which turning it on here turns on too."
        ),
        "sort_order": 8,
        "deprecated": False,
    },
    {
        "key": "workspaceRequestsEnabled",
        "name": "Workspace requests",
        "description": (
            "Let anyone who can sign in ask for a workspace of their own — its name, what it is "
            "for, the teammates to add and the Playground graphs to bring along — for Org and "
            "Super Admins to approve, send back with a question, or decline."
        ),
        "impact_when_off": (
            "Request a workspace and the requests screens disappear, the server refuses new and "
            "resubmitted requests, and nobody is reminded of waiting ones. Requests already sent "
            "are kept and come back when it is turned on again (the API still reads, withdraws "
            "and answers them); workspaces made from them keep everything. Nothing is deleted."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Approving creates the workspace, makes the requester its Workspace Admin and their "
            "teammates its Members, and moves the Playground graphs they chose into it with their "
            "views."
        ),
        "sort_order": 9,
        "deprecated": False,
    },
    {
        "key": "dataRequestsEnabled",
        "name": "Data requests",
        "description": (
            "Let anyone who can read a workspace ask for data to be connected to it — where it "
            "lives (Snowflake, Databricks, a dbt project, a file…), what of it, why, by when and "
            "who knows it — for the platform team to take on, connect, or decline."
        ),
        "impact_when_off": (
            "Ask for data and the data requests screens disappear, the server refuses new "
            "requests, and nobody is reminded of waiting ones. Requests already sent are kept and "
            "come back when it is turned on again (the API still reads, withdraws and answers "
            "them); data sources connected for them are kept. Nothing is deleted."
        ),
        "category_id": "auth",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Org and Super Admins answer every workspace's requests under Workspaces → Requests. "
            "A workspace's admins may start and connect that workspace's requests, and a source's "
            "named Owner or Stewards may connect a request as that source. Nobody answers their own."
        ),
        "sort_order": 10,
        "deprecated": False,
    },
    # ── Lineage ────────────────────────────────────────────────────────────────
    {
        "key": "versioningEnabled",
        "name": "Version control",
        "description": (
            "Drafts, reviews, publishing, history and rollback for data sources — the whole "
            "change-management workflow."
        ),
        "impact_when_off": (
            "Every version-control surface is hidden and canvases become view-only: no drafts, no "
            "reviews, no publishing, no blank models. Existing history is KEPT and stays safe, "
            "background sync of already-versioned data keeps running, and nothing is deleted — "
            "turning it back on restores everything exactly as it was."
        ),
        "category_id": "lineage",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "The widest switch on this page: it withdraws editing as well as versioning, because "
            "an edit with nowhere to be reviewed is just an unaudited write."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "forksEnabled",
        "name": "Forks",
        "description": (
            "Let people fork a data source's graph: a copy of its own to work in, with its own "
            "drafts and history, that reads the graph it came from and proposes its changes back "
            "as a review. Needs Version control."
        ),
        "impact_when_off": (
            "No fork can be made, and every fork becomes read-only: nothing is saved, imported, "
            "reverted or published on one, and a fork's reviews can't be opened, approved or "
            "merged. Forks stay listed and readable, and can still be moved to the trash and "
            "restored. Turning this off never touches a parent graph and deletes nothing — "
            "turning it back on restores every fork as it was."
        ),
        "category_id": "lineage",
        "type": "boolean",
        # OFF by default: forks are still being built — taking a parent's newer work into a fork,
        # and the screens to work in one, come next — so a deployment opts in.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Forks need Version control on; with it off, this switch changes nothing. A fork "
            "costs its parent nothing in the graph store — it reads through the parent's graph — "
            "but its reviews merge into the parent, so turn this on where teams should be able to "
            "propose changes from a copy of their own."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "residencyEnabled",
        "name": "Graph residency",
        "description": (
            "FalkorDB keeps graphs by their class and each master's memory: Always, Standard and "
            "Coldline, the capacity loop, admission, placement. Needs Version control."
        ),
        "impact_when_off": (
            "Every graph stays loaded, as before residency. Turning it off brings evicted graphs "
            "back as memory allows — until then they read from Postgres — so make room first. "
            "The classes and the values are kept, and apply again once it is on."
        ),
        "impact_when_on": (
            "FalkorDB keeps each graph by its class — Always, Standard or Coldline — and by each "
            "master's memory. The first eviction waits 90 seconds after it is turned on. An "
            "evicted graph reads from Postgres, more slowly, until it is loaded again when it is "
            "needed, and loads wait for room on their master. Every FalkorDB master needs a "
            "maxmemory, and every pod must run this release first. The values are under Admin → "
            "Versioned graphs → Settings → Memory & residency. Turning it off brings graphs back "
            "as memory allows."
        ),
        "category_id": "lineage",
        "type": "boolean",
        # OFF by default: residency starts evicting graphs from memory, and that needs every pod on
        # this release and a maxmemory on every master first — so a deployment opts in.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": "/docs/versioning-forks-and-residency#16-turning-residency-on",
        "admin_hint": (
            "Graph residency needs Version control on. Before turning it on, give every FalkorDB "
            "master a maxmemory and run this release on every pod, and set the classes and values "
            "you want under Admin → Versioned graphs → Settings → Memory & residency. Each change "
            "of this switch, the grace period, and every eviction and load are recorded in the "
            "activity log."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "candidateKeysEnabled",
        "name": "New-version builds",
        "description": (
            "A large publish, rebuild or move builds the graph's next version in a second FalkorDB "
            "key while the current one keeps serving, then switches readers to it. Needs Version "
            "control."
        ),
        "impact_when_off": (
            "Every change is written into the key that serves reads, as before: during a large "
            "import, readers may see the graph partly updated. Builds that haven't started copying "
            "are cancelled and their changes are written in place; builds already copying finish."
        ),
        "impact_when_on": (
            "A publish that changes more rows than the threshold, and rebuilds and moves of "
            "platform-owned keys, are built in a second key: readers keep the current version, "
            "complete, until the new one is checked and switched to. A copy needs room on its node "
            "for a second copy of the graph; with no room the build waits, or is seeded from "
            "Postgres elsewhere. The settings are under Admin → Versioned graphs → Settings → "
            "New-version builds."
        ),
        "category_id": "lineage",
        "type": "boolean",
        # OFF by default: a build doubles a graph's memory on its node while it runs, so a
        # deployment opts in once its FalkorDB has the room and every pod runs this release.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": "/docs/versioning-projection-and-cache",
        "admin_hint": (
            "New-version builds needs Version control on. Check that FalkorDB has room for a "
            "second copy of your largest graphs, and set the threshold and room under Admin → "
            "Versioned graphs → Settings → New-version builds, and the pacing under Updates & "
            "loading. Each build's steps, switches and failures are recorded in the activity log."
        ),
        "sort_order": 5,
        "deprecated": False,
    },
    {
        "key": "importInMemoryReconcile",
        "name": "Reconcile imports in memory",
        "description": (
            "An import compares its file with the graph in memory, a batch at a time, and writes "
            "into Postgres only the rows that change something. Needs Version control."
        ),
        "impact_when_off": (
            "Every row of an import's file is staged in Postgres before it is compared with the "
            "graph, as before. An import already under way keeps the way it started."
        ),
        "impact_when_on": (
            "A file sent again with a few rows changed — a full snapshot — stages only those rows "
            "whole: the rest are recorded in a few bytes each, so the import writes a fraction of "
            "the staged rows and WAL, and finishes sooner. The file is read twice, nodes then "
            "edges. Imports into an empty graph, and into types matched by team keys, run as "
            "before. Applies to imports that start after it is turned on."
        ),
        "category_id": "lineage",
        "type": "boolean",
        # OFF by default: a hotfix for imports of full snapshots, so a deployment opts in, and turns
        # it back off without a redeploy if anything about an import looks wrong.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": "/docs/versioning-import-export#3f-reconciling-in-memory",
        "admin_hint": (
            "Turn this on where imports send whole snapshots that change little each time. The "
            "import workers need the memory for it: about 12 bits per name the file holds (about "
            "250 MB for a 4 GB file), with 8 GiB per worker pod. Results are the same either "
            "way; only what is written to get there differs."
        ),
        "sort_order": 4,
        "deprecated": False,
    },
    {
        "key": "traceEnabled",
        "name": "Lineage trace",
        "description": (
            "Follow a node's lineage upstream and downstream across the graph, from the graph and "
            "context views."
        ),
        "impact_when_off": (
            "The Trace button disappears from the toolbars and the server refuses trace requests. "
            "People can still browse and expand the graph by hand — they just can't ask it to "
            "walk the lineage for them."
        ),
        "category_id": "lineage",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Trace can be expensive on very large graphs. Turning it off is a legitimate way to "
            "protect a struggling provider without taking the whole view away."
        ),
        "sort_order": 3,
        "deprecated": False,
    },
    # ── Data governance ────────────────────────────────────────────────────────
    {
        "key": "graphExportEnabled",
        "name": "Export graph data",
        "description": (
            "Let people download the lineage data itself — the nodes and edges of a graph — as a "
            "file they can take away."
        ),
        "impact_when_off": (
            "The export controls disappear and the server refuses every export: streamed, as a job, "
            "and its download. Everything inside the product is unaffected: people can still read, filter "
            "and trace every graph they have access to. Files already downloaded are not recalled — "
            "this stops new ones leaving."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "This is the switch that decides whether your lineage can leave the product. Note that "
            "'Export layers' only covers the SCHEMA — the shape of your estate. This one covers the "
            "data. If you are turning one off for confidentiality, you almost certainly want both."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "nativeQueryEnabled",
        "name": "Native read-only queries",
        "description": (
            "Let people who can query a data source write and run their own read-only queries "
            "on it, in its own language (Cypher, on FalkorDB and Neo4j), from the search panel's "
            "Cypher tab."
        ),
        "impact_when_off": (
            "Edit and run disappears from the Cypher tab and the server refuses every native "
            "query. Searches, and the compiled Cypher the Cypher tab shows and copies, are "
            "unaffected. Who may run them otherwise is decided by the "
            "'workspace:native-query:read' permission and by view shares that opt in."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A native query reads the whole data source, not only the view it starts from. Writes "
            "are refused, and every run is capped in rows, time and size and recorded in the "
            "activity log. Turn this off to withdraw the feature everywhere at once; to withdraw "
            "it from some people, remove the permission from their role instead."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "aiAssistantEnabled",
        "name": "AI assistant",
        "description": (
            "Let people ask questions about their data, lineage and this product in plain "
            "language, have searches written for them, and let other teams' agents read the "
            "product's knowledge over MCP. Answers are made by the AI service an administrator "
            "connects under Administration → AI."
        ),
        "impact_when_off": (
            "The assistant, Ask AI in the search panel and the MCP endpoints disappear, "
            "and the server refuses every AI request, including delegations already in flight. "
            "Searching, tracing and the rule-based Ask in plain words are unaffected."
        ),
        "category_id": "governance",
        "type": "boolean",
        # OFF by default: answering means sending a question and the metadata it needs to a
        # model the deployment chooses, which an administrator decides to allow.
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turning this on sends people's questions, and the names, descriptions and property "
            "values the answers need, to the AI connection set under Administration → AI. What "
            "may be sent is set there. The assistant only ever reads, as the person asking; who "
            "may use it is the 'ai:assistant:use' permission."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "enterpriseViewPolicy",
        "name": "Publishing views to everyone",
        "description": (
            "How far a workspace may open publishing on its own. Publishing a view makes it "
            "readable by anyone signed in, and gives them read-only access to the data source "
            "behind it."
        ),
        "impact_when_off": (
            "This is a ceiling, not a switch — it caps how open any workspace can be, and no "
            "workspace admin can go past it. 'Always require approval' overrides workspaces that "
            "have opened publishing to their members: they can still ASK, and a publisher still "
            "answers. 'Not available' withdraws the tier from new work — views already published "
            "keep working and can still be unpublished, which is never blocked."
        ),
        "category_id": "governance",
        "type": "string",
        "default_value": json.dumps("workspaces"),
        "options": json.dumps([
            {"id": "workspaces", "label": "Workspaces decide"},
            {"id": "request", "label": "Always require approval"},
            {"id": "off", "label": "Not available"},
        ]),
        "help_url": None,
        "admin_hint": (
            "Leave this on 'Workspaces decide' unless your organisation needs a rule that a "
            "workspace admin cannot opt out of. What these views expose is metadata — names, "
            "types and the lineage between them — so the default is deliberately open; tightening "
            "it everywhere is a real cost to how people share their work. If only a few sources "
            "are sensitive, mark THOSE restricted in the workspace's Views tab instead of "
            "closing the whole platform."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "blankModelsEnabled",
        "name": "Build lineage from scratch",
        "description": (
            "Let people create a lineage model by hand, with no data source behind it — drawing the "
            "nodes and edges themselves."
        ),
        "impact_when_off": (
            "Lineage must come from a connected data source. The blank-model option disappears from "
            "the View wizard and the server refuses to provision one. Every blank model already "
            "built keeps working and stays editable — this only stops NEW ones."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this off if your rule is that all lineage must trace back to a real system. A "
            "hand-drawn model looks exactly like a discovered one on the canvas, and once it is in "
            "the estate nobody downstream can tell which is which."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "viewPortabilityEnabled",
        "name": "View versions, import and export",
        "description": (
            "Keep a history of each view's design that people can compare and restore, and let "
            "them move views between environments as files, with or without their graph data. "
            "Export views and Import views decide which directions are allowed."
        ),
        "impact_when_off": (
            "Versions, Export and Import disappear from every view, the Explorer and the View "
            "wizard, and the server refuses those requests. Views keep working exactly as they "
            "are, and versions keep being recorded, so turning this on later shows each view's "
            "whole history. Imports already waiting in a draft go live, or are discarded, with "
            "their draft."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A preview. Turn it on to try moving views from one environment to another, for "
            "example from development to production, and to give people a view's history."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "viewExportEnabled",
        "name": "Export views",
        "description": (
            "Let people download a view — its layers, assignments and settings — as a file, to "
            "bring it into another environment or keep a copy of its design."
        ),
        "impact_when_off": (
            "The Export actions disappear and the server refuses to build the file. Views keep "
            "working and their version history is unaffected. Files already downloaded are not "
            "recalled — this stops new ones leaving."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A view file holds the view's design and the names and types of the entities it "
            "places, not the graph data itself; exporting the data is 'Export graph data'. "
            "Turn both off if nothing about your lineage should leave the product."
        ),
        "sort_order": 3,
        "deprecated": False,
    },
    {
        "key": "viewImportEnabled",
        "name": "Import views",
        "description": (
            "Let people bring a view in from a file exported by another environment, check it "
            "against a data source here, and create or update a view from it."
        ),
        "impact_when_off": (
            "The Import journey disappears from the View wizard and the server refuses uploads. "
            "Views can still be built in the wizard, and exporting still works."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this off to make every view in this environment be built here, in the wizard, "
            "rather than arrive as a file from somewhere else."
        ),
        "sort_order": 4,
        "deprecated": False,
    },
    {
        "key": "dataSourceMetadataEnabled",
        "name": "Data source details",
        "description": (
            "Let people describe each data source — what it is, links to read more, and tags — and "
            "say whether to trust it: how sensitive it is (Public, Internal, Confidential or "
            "Restricted) and whether it is Certified, In review or Deprecated. Each source also "
            "shows how it was connected and its history."
        ),
        "impact_when_off": (
            "Details can no longer be changed, and the About card, the trust badges, the tags "
            "filter and a source's Activity tab disappear. Everything already written is kept and "
            "comes back when it is turned on again. Nothing is deleted."
        ),
        "category_id": "governance",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A preview. Anyone who manages a source edits its description, links and tags; its "
            "sensitivity and status are set by the workspace's admins and the source's named Owner "
            "and Stewards. Turning this on also lets people name a source's data contacts, as "
            "Questions and conversations does."
        ),
        "sort_order": 5,
        "deprecated": False,
    },
    # ── Display & UI ──────────────────────────────────────────────────────────
    {
        "key": "nodeSortingEnabled",
        "name": "Node sorting controls",
        "description": (
            "Let people choose how nodes are ordered inside a Context View layer — alphabetical, "
            "by type, by size, or a hand-arranged custom order (drag to reorder in a draft)."
        ),
        "impact_when_off": (
            "The per-layer sort menu and drag-to-reorder disappear from the canvas. Orders already "
            "saved on a view still RENDER exactly as curated — this only removes the controls for "
            "changing them, so nothing anyone published is disturbed."
        ),
        "category_id": "display",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A kill switch for staged rollouts or locked-down estates where view curation is owned "
            "by a central team. Off = consumers see curated views verbatim and cannot re-sort."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    # ── Semantic layers ────────────────────────────────────────────────────────
    {
        "key": "semanticLayerEditMode",
        "name": "Edit semantic layers",
        "description": (
            "Create, change and delete semantic layers — the entity types, relationships and "
            "hierarchy that give a raw graph its meaning."
        ),
        "impact_when_off": (
            "Semantic layers become read-only for everyone, including admins: the editor opens but "
            "cannot save, and the server refuses create, update, delete, new-version and import — "
            "importing is editing, it just arrives as a file. Publishing, cloning and exporting "
            "still work, and every existing layer keeps doing its job."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Freeze the semantic model during a migration or an audit. Because every view resolves "
            "through these layers, a careless edit here is felt everywhere at once."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "semanticLayerNonAdminEditing",
        "name": "Let non-admins edit layers",
        "description": (
            "Allow people who are not platform admins to create and change semantic layers, "
            "provided they hold the permission to manage them."
        ),
        "impact_when_off": (
            "Only platform admins can write to a semantic layer. Everyone else keeps read access "
            "and their edit controls are hidden — the server refuses their writes even if they "
            "otherwise hold the manage permission. Note this includes your workspace admins and "
            "data engineers, who can edit layers today."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        # ON by default, deliberately — see 20260714_1400_layer_editing_default.
        #
        # The registry shipped this as `false`, but the flag was never enforced, so no deployment
        # ever CHOSE admins-only: it was a default nobody could feel. Enforcing it now at `false`
        # would have silently taken semantic-layer editing away from `workspace_admin` and
        # `workspace_data_engineer` — the second of which exists to do exactly that job. So the
        # switch starts where behaviour already is, and an admin who wants the restriction turns
        # it off on purpose. Permission (`workspace:ontology:manage`) still applies underneath;
        # this only decides whether a non-admin who HAS that permission may use it.
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this off to make semantic layers an admin-only surface — worth doing if your "
            "layers are shared governance objects and a workspace-level change would ripple into "
            "workspaces its author doesn't own. It has no effect while 'Edit semantic layers' is "
            "off: that switch stops everyone, admins included."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "semanticLayerImportEnabled",
        "name": "Import layers",
        "description": (
            "Bring a semantic layer in from an exported JSON file — as a new layer, or as a new "
            "version of an existing one."
        ),
        "impact_when_off": (
            "The Import button disappears and the server refuses uploads. Layers can still be "
            "built and edited in the UI, and exporting still works."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this off to keep every change to the semantic model going through the editor, "
            "where it is reviewable, rather than arriving as a bulk file."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "semanticLayerExportEnabled",
        "name": "Export layers",
        "description": (
            "Download a semantic layer as JSON — for backup, for review, or to move it to another "
            "environment."
        ),
        "impact_when_off": (
            "The Export button disappears and the server refuses the download. Reading and editing "
            "layers in the UI is unaffected."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A semantic layer describes the shape of your estate. If that shape is itself sensitive, "
            "this is the switch that stops it leaving."
        ),
        "sort_order": 3,
        "deprecated": False,
    },
    {
        "key": "semanticLayerAutoSuggest",
        "name": "Suggest from graph",
        "description": (
            "Profile a connected data source and score the existing semantic layers against it, so "
            "onboarding can recommend the layer that actually fits."
        ),
        "impact_when_off": (
            "The suggestion step disappears from the onboarding and data-source wizards, along with "
            "the match percentages, and the server refuses to score. People choose a layer from the "
            "list by hand — which, with several similarly-named layers, is genuinely harder."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Scoring reads the source's cached profile, not the source itself, so it is cheap. Turn "
            "it off only if you want layer choice to be a deliberate human decision every time."
        ),
        "sort_order": 4,
        "deprecated": False,
    },
    {
        "key": "semanticLayerVersionHistory",
        "name": "Layer history & audit",
        "description": (
            "Show every past version of a semantic layer and the audit trail of who changed what, "
            "and when."
        ),
        "impact_when_off": (
            "The history and audit tabs disappear and the server refuses to serve them. Nothing is "
            "deleted: every version is still retained, and it all comes back the moment this is "
            "switched on again."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "This hides the audit trail from users — it does not stop it being recorded. If you are "
            "turning it off for compliance reasons, check that hiding is what the requirement asks for."
        ),
        "sort_order": 5,
        "deprecated": False,
    },
    {
        "key": "semanticLayerCreation",
        "name": "Create semantic layers",
        "description": (
            "Start new semantic layers — a blank draft, one built from a graph, a clone of an "
            "existing layer, or a file imported as a new layer."
        ),
        "impact_when_off": (
            "Nobody can start a new semantic layer, admins included: New semantic layer, Clone and "
            "Import as new are switched off and the server refuses them. Existing layers can still "
            "be changed, versioned, published and exported, and data sources can still be given "
            "any of them. Playground members still make layers of their own there."
        ),
        "category_id": "semantic_layers",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn this off to keep the set of layers fixed — while you consolidate near-duplicates, "
            "say — without freezing the ones in use. Who may create layers when it is on is the "
            "workspace:ontology:create permission, which every role that manages layers holds by "
            "default."
        ),
        "sort_order": 6,
        "deprecated": False,
    },
    # ── Notifications ──────────────────────────────────────────────────────────
    {
        "key": "announcementsEnabled",
        "name": "Announcements",
        "description": "Show announcement banners to everyone using the product.",
        "impact_when_off": (
            "Banners stop appearing for everyone — the server serves no announcements at all. Your "
            "individual announcements are HIDDEN, not deactivated: turn this back on and they "
            "return exactly as they were."
        ),
        "category_id": "notifications",
        "type": "boolean",
        "default_value": json.dumps(True),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "The fastest way to silence every banner at once without going through them one by one."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "conversationsEnabled",
        "name": "Questions and conversations",
        "description": (
            "Let anyone who can open a view or a data source ask the people behind it about it — "
            "its owners and the people named as its data contacts — openly or privately, mention "
            "colleagues who can open it too, answer and accept answers, and watch a view or a "
            "source for new questions. Workspace admins name each source's Owner and Stewards."
        ),
        "impact_when_off": (
            "Questions, profiles and question counts disappear, and nobody can ask, reply, edit, "
            "watch or (unless Data source details is on) change a source's data contacts; "
            "reminders and watcher notices stop. Everything already said is kept and comes back "
            "when it is turned on again (the API still reads, closes and deletes it), and deleted "
            "messages are still blanked after 30 days. Nothing else is deleted."
        ),
        "category_id": "notifications",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "A preview. A question reaches only people who can open what it is about; private "
            "questions are seen by the people in them, the view's owners or the source's data "
            "contacts, and the workspace's admins."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    # ── Experimental ───────────────────────────────────────────────────────────
    {
        "key": "toursEnabled",
        "name": "Guided product tours",
        "description": (
            "Offer new users an interactive, in-product walkthrough of the workspace — a spotlight "
            "tour of search, navigation, personas, and help — and let anyone replay it from Help."
        ),
        "impact_when_off": (
            "No tour is ever shown or offered, and the 'Take the tour' action is hidden. Nothing "
            "else changes — the Help panel and every guide stay available. This is a preview; it "
            "ships off until you switch it on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn on to greet first-time users with a short guided tour. It's client-side only and "
            "safe to toggle at any time; users can always skip or replay it."
        ),
        "sort_order": 0,
        "deprecated": False,
    },
    {
        "key": "canvasLayerFoldEnabled",
        "name": "Fold distant layers",
        "description": (
            "Offer a Fold button on the Context View: layers outside the part of the canvas being "
            "read fold into slim spines, so a wide view fits on screen and a line into a folded "
            "layer lands on its spine instead of scrolling away."
        ),
        "impact_when_off": (
            "The Fold button disappears and every layer stays at full width; a wide view scrolls "
            "sideways, and lines to layers out of sight show as ghosts at the canvas edge. Folding "
            "one layer by hand from its header keeps working. This is a preview; it ships off "
            "until you switch it on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Worth turning on for views with many layers. Each person still chooses whether to fold "
            "— this only offers the button. Client-side only and safe to toggle at any time."
        ),
        "sort_order": 1,
        "deprecated": False,
    },
    {
        "key": "canvasLineageRollupEnabled",
        "name": "Roll up lineage to unloaded entities",
        "description": (
            "Retired: this switch no longer does anything. A line whose far end is an entity the "
            "canvas has not loaded — inside a collapsed container, say — always rolls up to the "
            "nearest container on screen, because where that entity sits is how the canvas tells "
            "lineage inside the view from lineage that leaves it."
        ),
        "impact_when_off": (
            "None. The switch is retired and nothing reads it; roll-ups are always on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Nothing to decide: the switch is retired and will be removed in a later release."
        ),
        "sort_order": 2,
        "deprecated": False,
    },
    {
        "key": "placementContractEnabled",
        "name": "One placement rule for every view surface",
        "description": (
            "Decide which layer each entity sits in with one shared rule everywhere: the canvas, "
            "Layer Studio, the trace overlay, search badges, Build Mode and view imports, so they "
            "can no longer disagree."
        ),
        "impact_when_off": (
            "Every surface keeps today's placement, including its known disagreements: an entity "
            "type two layers claim can land in either column depending on load order, and Layer "
            "Studio can show a different column from the canvas. Saved views are not changed "
            "either way. While it is on, an entity created in an open view is pinned to a layer "
            "only where the rule would put it elsewhere, so after turning it off such entities "
            "follow today's rules. This is a preview; it ships off until you switch it on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Run the placement dry run first (python -m backend.scripts.placement_dry_run) and "
            "review the views it lists. While this is on, creating a view or saving its layers "
            "refuses a new or changed layer rule that can never match. Safe to switch back off "
            "at any time."
        ),
        "sort_order": 3,
        "deprecated": False,
    },
    {
        "key": "viewMembershipEnabled",
        "name": "Narrow: chosen entities and what they reach",
        "description": (
            "Narrow a Context View to the entities you choose and what they reach — what is "
            "inside them, their sources and consumers one step out or the whole way — worked "
            "out on the server, so it is the same answer for everyone and for any script. "
            "Save as view keeps a narrowing as a view of its own: a list of its members, "
            "auto-updating or a snapshot."
        ),
        "impact_when_off": (
            "Narrow and Save as view (as a list) are not offered, and POST /graph/members, "
            "/graph/members/plan, /views/from-members and a list view's membership routes are "
            "refused. Views already made as lists keep the members they last had and stop "
            "updating; an auto-updating one says its updates are paused, and catches up when it "
            "is opened with this on again. Other views, searches, Isolate and traces work exactly "
            "as before. This is a preview; it ships off until you switch it on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": "/guide/exploring-graph#show-only-some-entities-and-what-they-reach",
        "admin_hint": (
            "Sources and consumers also need Lineage trace on. Each narrowing is one resolution, "
            "cached and shared by everyone who asks the same question, and paced by the trace's "
            "fair-share bucket when fair share is on."
        ),
        "sort_order": 4,
        "deprecated": False,
    },
    {
        "key": "searchViewsEnabled",
        "name": "Subset views: a search's matches as a view",
        "description": (
            "Save an Advanced Search's matches inside a view as a view of their own — always "
            "current, any size, created at once — laid out like the view it came from and "
            "shared like any other view."
        ),
        "impact_when_off": (
            "Save as view is not offered on search results, subset views can't be made or "
            "edited, and their layers say the preview is off instead of listing matches. Nothing "
            "saved changes, and every other view works as before. This is a preview; it ships off "
            "until you switch it on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": "/guide/managing-views#subset-views-a-searchs-matches-as-a-view",
        "admin_hint": (
            "Turn it on once the web app that ships with it is deployed. Each layer of a subset "
            "view is one search, shared by every view and viewer asking the same question, served "
            "from its last complete answer for a few minutes after the data changes "
            "(DEEP_SEARCH_VIEW_FEED_REUSE), and scanned in a lane of its own "
            "(DEEP_SEARCH_VIEW_FEED_LANE) paced by the view-feed fair-share bucket."
        ),
        "sort_order": 5,
        "deprecated": False,
    },
    {
        "key": "revisionViewerEnabled",
        "name": "Revision history viewer: the graph as it was",
        "description": (
            "Open a data source's published graph as it was at any past revision, or at the end "
            "of a past month, read-only, with what changed since — and compare any two revisions. "
            "Needs Version control."
        ),
        "impact_when_off": (
            "The graph opens only as it is now: a view's History shows each revision's changes, "
            "but no past revision can be opened on the canvas or compared with another. Nothing "
            "is changed or deleted. This is a preview; it ships off until you switch it on."
        ),
        "category_id": "experimental",
        "type": "boolean",
        "default_value": json.dumps(False),
        "options": None,
        "help_url": None,
        "admin_hint": (
            "Turn it on once the web app that ships with it is deployed. A past revision is the "
            "published graph with everything changed since put back: it costs what changed since, "
            "never the whole graph — about 1.2 KB of memory per changed entity in each API "
            "process while it is open — and one more than GRAPHVER_REVISION_REWIND_MAX changes "
            "back (100,000 by default) can be compared and exported but not opened."
        ),
        "sort_order": 6,
        "deprecated": False,
    },
]
