"""What each feature flag ACTUALLY does — declared in code, because only code can know.

The registry had a column called ``implemented``, and an admin could tick it. That is a
checkbox asserting a fact about the source tree, owned by someone who cannot change the
source tree. It drifted immediately: it claimed ``signupEnabled`` and ``traceEnabled`` were
unwired (both are), while eight of the twelve toggles it presented as real did nothing at
all — no server gate, no UI effect. An admin could turn "Import" off and users would go on
importing. A switch that reports its own state incorrectly is worse than no switch, because
it is *trusted*.

So the facts move here, to the one place that cannot lie about the code: the code.

    THE SPLIT
    ---------
    CODE owns the FACTS   — where a flag is enforced, what disappears, whether it is wired
                            at all. Not editable from the admin UI, because editing it would
                            not change what the server does.
    THE DB owns the PROSE — name, description, admin hint, the impact sentence. An admin may
                            reword any of it; `feature_definitions` stays the content store.

``tests/test_feature_wiring.py`` holds the two halves together: every flag that declares a
server gate must have its key read somewhere in ``backend/app``, and every flag that declares
a UI surface must have its key read somewhere in ``frontend/src``. Delete a gate and the test
fails; add a flag and forget to wire it and the test fails. The registry cannot go back to
lying without someone deliberately editing this file to say so.

POSTURE is the other thing only code can decide: what to assume when the flag CANNOT be read
(database down, row missing). A `capability` flag fails OPEN — a database hiccup must never
black out whole product areas. A `security` flag fails CLOSED — if we cannot tell whether the
admin left the door open, we assume they wanted it shut, because the cost of guessing wrong is
unbounded in one direction and merely annoying in the other.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Posture = Literal["capability", "security"]

#: Where a flag is in its life. This is the answer to two questions that had none:
#:
#:   "How do I add a flag for a feature I am still BUILDING?"
#:       `experimental`. The drift guard's both-halves rule is relaxed (the halves don't exist
#:       yet), but the flag must default OFF — shipping a half-built feature switched on is how a
#:       preview becomes an incident. The page badges it so an admin knows what they're turning on.
#:
#:   "What happens when a feature stops being optional?"
#:       `deprecated`. The flag is on its way out: you remove the gates from the code, and the
#:       guard then enforces the OPPOSITE of the usual rule — the key must appear NOWHERE in
#:       either tree. Then you delete the definition and the stored value is cleaned up.
#:
#: Without this, a flag has only two states — "exists" and "gone" — and the space between them is
#: where dead switches accumulate. Every flag on this page is a permanent obligation until somebody
#: deliberately ends it, and nothing in the system was asking anybody to.
Stage = Literal["experimental", "active", "deprecated"]


@dataclass(frozen=True)
class FeatureWiring:
    """The code-owned truth about one flag."""

    key: str

    #: Fail-open (capability) or fail-closed (security) when the flag can't be resolved.
    posture: Posture

    #: Where it is in its life. See `Stage`. Defaults to the only state worth shipping.
    stage: Stage = "active"

    #: Where the SERVER refuses when this is off. Empty = no server enforcement, which means
    #: the flag is cosmetic and anyone who knows the URL still has the feature.
    server_gates: tuple[str, ...] = ()

    #: What the CLIENT stops offering when this is off. Empty = the UI still shows the
    #: affordance and the user earns a 403 by clicking it.
    ui_surfaces: tuple[str, ...] = ()

    #: What keeps working when it's off — the reassurance half. Turning a feature off makes it
    #: unavailable, not destructive: nothing is deleted, reads stay open.
    still_allowed: tuple[str, ...] = ()

    #: Flags that must be ON for this one to mean anything.
    depends_on: tuple[str, ...] = field(default_factory=tuple)

    @property
    def fail_safe_default(self) -> bool:
        """What to assume when the flag cannot be read. See the module docstring."""
        return self.posture == "capability"

    @property
    def enforced_server_side(self) -> bool:
        """False means the toggle is decoration: the endpoint is still reachable."""
        return bool(self.server_gates)

    @property
    def must_default_on(self) -> bool:
        """The policy, in code: a working feature is AVAILABLE unless an admin says otherwise.

        Users cannot ask for a capability they have never seen, so a capability flag that ships OFF
        is a feature nobody discovers and nobody requests — it just quietly isn't part of the
        product. Defaulting them ON is the difference between "an admin may restrict this" and "an
        admin must go and find this".

        SECURITY flags are exempt, and `signupEnabled` is why the exemption exists: ON there does
        not mean "users can see a feature", it means any stranger who reaches the login page can
        create an account. A blanket default-ON rule would have opened the door on every fresh
        deployment in the name of discoverability.

        EXPERIMENTAL flags are exempt in the other direction: they must default OFF, because the
        feature is not finished and switching an unfinished thing on for everyone is not a preview,
        it's an incident.
        """
        return self.stage == "active" and self.posture == "capability"

    @property
    def wired(self) -> bool:
        """Does this flag change anything at all? This is what ``implemented`` always meant —
        it was simply stored where it could be wrong."""
        return bool(self.server_gates) or bool(self.ui_surfaces)


FEATURE_WIRING: dict[str, FeatureWiring] = {
    # ── Analytics ──────────────────────────────────────────────────────────────
    "analyticsWorkspaceVisibility": FeatureWiring(
        key="analyticsWorkspaceVisibility",
        # SECURITY: it widens what Analytics reports past what workspace
        # permissions allow, so an unreadable value must mean the narrower
        # world — follow RBAC.
        posture="security",
        server_gates=(
            "GET /admin/analytics/* — when on, workspace names and figures are "
            "reported for every workspace rather than only the reader's own. "
            "Does NOT grant access to the workspace itself.",
        ),
        ui_surfaces=(
            "Locked rows in the Workspaces table",
            "Redacted names in the workspace and view leaderboards",
        ),
        still_allowed=(
            "Platform-wide totals always count every workspace",
            "Opening a workspace still requires the usual permissions",
        ),
    ),
    "analyticsPrivacyMode": FeatureWiring(
        key="analyticsPrivacyMode",
        # SECURITY, and it is a LADDER rather than a switch — "strict" is the
        # narrow end, so an unreadable value resolves there. Failing to the
        # permissive end would publish per-person activity because a database
        # hiccup, and a disclosure cannot be taken back.
        posture="security",
        server_gates=(
            "GET /admin/analytics/* — decides whether a non-privileged reader "
            "is shown individual activity (internal, full) and operational "
            "health (full). Never affects workspace or view access, which "
            "follow the app's own permissions.",
        ),
        ui_surfaces=(
            "Leaderboards and per-person panels on Overview, Engagement and Content",
            "The freshness and access-friction sections of the Health tab",
        ),
        still_allowed=(
            "Platform-wide counts and trends at every level",
            "Full detail for workspaces the reader can already open",
            "Their own activity, at every level",
        ),
    ),
    "analyticsShowEmailAddresses": FeatureWiring(
        key="analyticsShowEmailAddresses",
        # SECURITY, though the honest framing is narrower than the others here.
        # It does not decide whether addresses are knowable — a view's creator
        # has always been a `mailto:` link in the Explorer drawer, ungated, to
        # anyone who can read the view. What it decides is whether a page that
        # RANKS things also carries several addresses at once, which is a
        # different artefact from a detail panel showing one. Unreadable
        # resolves to off for the usual reason: a disclosure cannot be undone.
        posture="security",
        server_gates=(
            "GET /admin/analytics/* — adds a contact address to a view's "
            "creator and to a workspace's contributors, only where the reader "
            "could already see that person's name. Never reaches the "
            "platform-wide activity ranking, whatever this is set to.",
        ),
        # No UI half, and deliberately. The client reads no flag: the address is
        # simply present in the payload or it is not, and the row renders what
        # arrived. The hostility this field usually guards against — a button
        # the UI keeps offering that now 403s — cannot occur here, because
        # nothing is offered. Contact off means no address and no link to
        # click, not a link that fails.
        ui_surfaces=(),
        still_allowed=(
            "Reaching a view's author from the view itself, which never needed this",
            "Everything the privacy level already governs — this can only narrow it",
        ),
    ),
    "analyticsPublicEnabled": FeatureWiring(
        key="analyticsPublicEnabled",
        # SECURITY, and for the same reason `semanticLayerNonAdminEditing` is:
        # this WIDENS who may read. If the value cannot be resolved we must
        # assume the operator wanted the narrower world — privileged only.
        # Failing open here would publish platform headcount and workspace
        # existence to everyone because a database hiccup, which is not a
        # mistake you can take back.
        posture="security",
        server_gates=(
            "GET /admin/analytics/* — a caller without system:audit:read, "
            "system:org-admin or system:admin is refused outright when this is off, "
            "and served a redacted document when it is on",
        ),
        ui_surfaces=(
            "The Analytics item in the sidebar, for non-privileged people",
            "The /analytics route guard",
        ),
        still_allowed=(
            "Administrators, auditors and organisation admins keep the full "
            "Analytics section regardless of this switch",
        ),
    ),
    # ── Lineage ────────────────────────────────────────────────────────────────
    "versioningEnabled": FeatureWiring(
        key="versioningEnabled",
        posture="capability",
        server_gates=(
            "versioning_gate.py — every /graph write (drafts, commits, merges, reverts)",
            "versioned_write_provider.py — backstop on the write-through path",
            "GET /playground/samples, POST /playground/samples/{sample_id}, POST /playground/graphs — a starter "
            "graph is a versioned graph (and a sample's first version and example draft)",
        ),
        ui_surfaces=(
            "Canvas edit mode, drafts, reviews and history",
            "Import/export menu on the context view",
            "Blank-model creation",
            "Version history timeline and PR drawer",
        ),
        still_allowed=(
            "Reading every canvas and view",
            "Existing history is kept — nothing is deleted",
            "Background sync of already-versioned data keeps running",
        ),
    ),
    # Preview: forks are still being built (taking a parent's newer work in, and the screens to work
    # in one, come next), so it ships OFF, and every read passes default=False rather than
    # fail_safe_default: a flag that cannot be found means forks are off, the answer a fresh
    # deployment gives.
    "forksEnabled": FeatureWiring(
        key="forksEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "POST /graphs/{id}/forks — making a fork",
            "Every write under /versioning to a fork's graph (graph_in_workspace) — its drafts, "
            "saves, publishes, pulls, reverts, restores to a commit, imports and the reviews it opens",
            "Approving, merging and editing a review from a fork or into one (pr_in_workspace), and "
            "the job that publishes or merges a large draft on a fork",
            "POST /resolve opening a draft on a fork, and every /graph write to one: /graph/changes, "
            "node and edge writes, /save and /commands/batch",
            "Importing a view or a view package into a draft on a fork",
        ),
        # No UI surface yet, and nothing is hidden: nothing in the app makes or changes a fork. The
        # Forks list on a data source's Version control tab lists them and moves them to the trash
        # and back, which stay allowed. The fork screens to come read this flag.
        ui_surfaces=(),
        still_allowed=(
            "Listing a graph's forks, and reading a fork: its data, views, canvas and history",
            "Moving a fork to the trash and restoring it, closing its review, exporting and "
            "freezing it",
            "The purge, the reaper, the backfill and every other background job",
            "Admin views",
            "Nothing is deleted — turning forks back on restores every fork as it was",
        ),
        depends_on=("versioningEnabled",),
    ),
    # Preview, like forks: residency is new, so it ships OFF and a deployment opts in once every pod
    # runs this release and every FalkorDB master has a maxmemory. It refuses no request: the
    # versioning worker reads it from the feature store at the start of each capacity pass
    # (residency_policy.switch_state) and decides there, and the API reads it lazily, with
    # default=False. Reads of a graph out of FalkorDB never depend on it.
    "residencyEnabled": FeatureWiring(
        key="residencyEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "Evicting graphs from FalkorDB — by class, idle time and each master's memory, after a "
            "90-second grace — in the versioning worker's capacity pass; off, the pass only brings "
            "evicted graphs back, through admission, as memory allows",
            "Holding a person's read lease on a graph and noting when it was read (last_read_at)",
            "Admission on a new graph's first seed, a move, an Adopt and a package seed, and a new "
            "graph's class from the policy",
        ),
        ui_surfaces=(
            "The Memory & residency category on Admin → Versioned graphs → Settings: the Graph "
            "residency switch, and its settings marked Inactive while it is off",
            "Each graph's class, Load now and Adopt in the list of every versioned graph on "
            "Admin → Versioned graphs",
        ),
        still_allowed=(
            "Every graph stays loaded, as before residency; an evicted graph reads from Postgres "
            "until it is brought back",
            "Setting classes and the residency values, Load now and Adopt",
            "Nothing is deleted — Postgres is the source of truth",
        ),
        depends_on=("versioningEnabled",),
    ),
    # Preview: building a graph's next version beside the key that serves it doubles its memory on
    # its node while the build runs, so it ships OFF and a deployment opts in. It refuses no request:
    # the versioning worker reads it from the feature store when it decides to start or switch a
    # build (build_policy.switch_state), and reads never depend on it.
    "candidateKeysEnabled": FeatureWiring(
        key="candidateKeysEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "Building a large publish, a rebuild or a move of a platform-owned key in a second "
            "FalkorDB key while the current one serves, then switching readers to it, in the "
            "versioning worker's projection pass",
        ),
        ui_surfaces=(
            "The New-version builds category on Admin → Versioned graphs → Settings: the "
            "New-version builds switch, and its settings marked Inactive while it is off",
            "The graphs building a new version, counted and listed on Admin → Versioned graphs",
            "Each graph's build progress in its Versioning tab, Data health and sync status",
        ),
        still_allowed=(
            "Every change is written into the serving key, paced, as before",
            "Changing the New-version build settings",
            "Nothing is deleted — Postgres is the source of truth",
        ),
        depends_on=("versioningEnabled",),
    ),
    # Preview: a hotfix for imports of full snapshots, OFF until a deployment opts in. It refuses
    # nothing: the import worker reads it when a job starts (import_worker._in_memory_switch) and
    # the job keeps the mode it started in. What an import does is the same either way.
    "importInMemoryReconcile": FeatureWiring(
        key="importInMemoryReconcile",
        posture="capability",
        stage="experimental",
        server_gates=(
            "Whether a new import job decides its unchanged rows in memory, a batch at a time, and "
            "stages them slim — reading the file twice, nodes then edges — or stages every row whole",
        ),
        ui_surfaces=(),
        still_allowed=(
            "Every import, with the same result: only how much it writes into Postgres differs",
            "An import already under way finishes the way it started",
        ),
        depends_on=("versioningEnabled",),
    ),
    # SECURITY: it decides whether a person's own query reaches a data source.
    # An unreadable value must refuse it, not guess.
    "nativeQueryEnabled": FeatureWiring(
        key="nativeQueryEnabled",
        posture="security",
        server_gates=("POST /graph/search/native — native read-only queries",),
        ui_surfaces=(
            "Edit and run in the search panel's Cypher tab",
            "The Query data switch on a view's shares",
        ),
        still_allowed=(
            "Searching, and the compiled Cypher the Cypher tab shows and copies",
            "Nothing is deleted — the activity log keeps every run",
        ),
    ),
    "aiAssistantEnabled": FeatureWiring(
        key="aiAssistantEnabled",
        # Fail closed: when the switch cannot be read, nothing is sent to a model.
        posture="security",
        stage="experimental",
        server_gates=(
            "Every /api/v1/ai route — chat, query drafting, conversations, AI administration and "
            "the MCP endpoints (knowledge and data)",
            "Read-only delegations to the AI service (api_key_auth), so tokens in flight stop too",
        ),
        ui_surfaces=(
            "The assistant panel and its launchers: the top bar, the command palettes and the "
            "canvas's Ask about this",
            "Ask AI in the search panel and Draft with AI in the Cypher tab",
            "Administration → AI",
        ),
        still_allowed=(
            "Searching, tracing and the rule-based Ask in plain words",
            "Nothing is deleted — conversations and AI settings are kept",
        ),
    ),
    "traceEnabled": FeatureWiring(
        key="traceEnabled",
        posture="capability",
        server_gates=("POST /graph/trace — upstream/downstream lineage traversal",),
        ui_surfaces=("Trace button in the graph and context view toolbars",),
        still_allowed=("Browsing and expanding the graph by hand",),
    ),
    # ── Editing ────────────────────────────────────────────────────────────────
    "editModeEnabled": FeatureWiring(
        key="editModeEnabled",
        posture="capability",
        server_gates=("Graph mutation routes — node/edge create, update and delete",),
        ui_surfaces=(
            "Edit controls in the entity drawer",
            "Node/edge editing on the canvas",
        ),
        still_allowed=("Reading every view", "Exporting data"),
    ),
    # ── View modes ─────────────────────────────────────────────────────────────
    "layoutTemplatesEnabled": FeatureWiring(
        key="layoutTemplatesEnabled",
        posture="capability",
        server_gates=(
            "Every /layout-templates route — the library, saves, shares, versions, favorites, "
            "featuring and requests to offer a template to everyone",
            "PUT /views/{id}/template-version — marking a view up to date with its template",
        ),
        ui_surfaces=(
            "Templates in the sidebar, its page, and the Dashboard's Layout templates",
            "The template library, Save as template and a workspace's default template on the "
            "View wizard's Layout step",
            "Save layers as a template in the view card menu and the canvas Import / Export menu",
            "Template update offers on a view's header and details",
            "Templates in search and the command palette",
        ),
        still_allowed=(
            "Views built from a template keep their layers and keep working",
            "Templates, shares, versions and favorites are kept — turning this on brings them back",
            "The layouts the View wizard suggests from the data itself",
        ),
    ),
    "allowedViewModes": FeatureWiring(
        key="allowedViewModes",
        posture="capability",
        server_gates=("POST/PUT /views — refuses a view whose type is not in the list",),
        ui_surfaces=("Layout picker in the View wizard",),
        still_allowed=(
            "Views already built in a removed layout keep working — the layout is "
            "withdrawn from NEW views, not deleted",
        ),
    ),
    # ── Sharing reach ──────────────────────────────────────────────────────────
    "enterpriseViewPolicy": FeatureWiring(
        key="enterpriseViewPolicy",
        # Capability, so it fails OPEN to "workspaces decide". A flag that
        # cannot be read must not silently become an org-wide publishing
        # freeze — the failure a person would report is "sharing broke",
        # with no clue a database hiccup caused it.
        posture="capability",
        server_gates=(
            "PUT /views/{id}/visibility — refuses a move TO enterprise the ceiling forbids",
            "POST /views — refuses creating one directly as enterprise",
            "POST /views/{id}/publish-request/approve — refuses to complete the publish",
        ),
        ui_surfaces=(
            "Enterprise tile in the View wizard, Share dialog and Details panel",
            "Bulk 'Publish to everyone' in the Explorer",
        ),
        still_allowed=(
            "Views already published keep working and stay readable",
            "UNPUBLISHING is never blocked — closing something down must always be possible",
            "Private and workspace sharing, and sharing with named people or groups",
        ),
    ),
    # ── Authentication ─────────────────────────────────────────
    "signupEnabled": FeatureWiring(
        key="signupEnabled",
        posture="security",
        server_gates=("POST /auth/register — refuses strangers without an invite",),
        ui_surfaces=("Create-account link on the login page",),
        still_allowed=("Invited users can always register", "Everyone can sign in"),
    ),
    # The OTHER door, and deliberately independent of signupEnabled: the common
    # posture is self-registration off + invite links on. Conflating the two is
    # what made invite links unusable on a default deployment.
    #
    # `capability`, not `security`, and the distinction is load-bearing here
    # because posture decides what happens when the flag CANNOT be read.
    # signupEnabled fails closed because an unreadable value must not admit
    # anonymous strangers. An invite is the opposite of a stranger: a signed,
    # expiring, use-capped, revocable credential an admin deliberately issued and
    # can revoke individually. Failing closed on a database hiccup would black
    # out the only entrance an invite-only deployment has, to protect against
    # someone who already holds a valid credential.
    "inviteLinksEnabled": FeatureWiring(
        key="inviteLinksEnabled",
        posture="capability",
        server_gates=(
            "POST /admin/users/invite — refuses to mint a new link",
            "GET /auth/verify-invite — reports the link as unusable",
            "POST /auth/signup — refuses an invited signup, killing links already in circulation",
        ),
        ui_surfaces=("Invite by Link button on Admin → Users",),
        still_allowed=(
            "Outstanding links stay listed so they can be reviewed and revoked",
            "Turning it back on revives every link that has not expired",
            "Existing users sign in as normal",
        ),
    ),
    # API keys. SECURITY, all three: each decides whether a credential is
    # honoured. An unreadable flag refuses the key (503) rather than guessing —
    # see ``api_key_auth._policy``.
    "apiKeysEnabled": FeatureWiring(
        key="apiKeysEnabled",
        posture="security",
        server_gates=(
            "Every request made with an API key — refused while off",
            "POST /me/api-keys and /me/api-keys/{id}/rotate — refuse to mint a key",
        ),
        ui_surfaces=("Create key and Rotate on Account → API keys",),
        still_allowed=(
            "Keys are kept, not deleted — turning this back on restores every key still in date",
            "Signing in with a browser, and everything done that way",
        ),
    ),
    "apiKeyMaxLifetime": FeatureWiring(
        key="apiKeyMaxLifetime",
        posture="security",
        server_gates=(
            "Every request made with an API key — a key older than the maximum is refused as expired",
        ),
        still_allowed=("Keys younger than the maximum keep working until their own expiry",),
    ),
    "apiKeySsoSignInWindow": FeatureWiring(
        key="apiKeySsoSignInWindow",
        posture="security",
        server_gates=(
            "Every request made with an API key — paused while its owner's last identity-provider "
            "sign-in is older than the window",
        ),
        still_allowed=(
            "A paused key resumes when its owner signs in again; nothing is revoked",
            "Owners who sign in with a password are not affected",
        ),
    ),
    "serviceAccountUnmanagedGrace": FeatureWiring(
        key="serviceAccountUnmanagedGrace",
        posture="security",
        server_gates=(
            "Every request made with a service account's API key — paused once the account has "
            "had no manager in good standing for longer than this",
        ),
        still_allowed=(
            "A paused key works again as soon as a manager is appointed; nothing is revoked",
            "Personal keys are not affected",
        ),
    ),
    # Widens who may mint a key: when it cannot be read, assume it is off.
    "apiKeySsoRoundTripStepUp": FeatureWiring(
        key="apiKeySsoRoundTripStepUp",
        posture="security",
        server_gates=(
            "POST /me/api-keys and /me/api-keys/{id}/rotate — a session from a portal connection, "
            "which can neither prove a fresh sign-in nor be asked, is refused "
            "(step_up_unavailable) while off",
        ),
        still_allowed=(
            "Using, describing and revoking existing keys",
            "Creating keys after a proven identity-provider sign-in, a gateway's confirmation, "
            "or with a password",
        ),
    ),
    # Widens who learns which workspaces exist: when it cannot be read, assume it
    # is off, and a workspace's name stays with the people who can open it.
    "workspaceDirectoryEnabled": FeatureWiring(
        key="workspaceDirectoryEnabled",
        posture="security",
        server_gates=(
            "GET /workspace-directory — refused while off",
            "POST /access-requests and GET /me/access-requests — name a workspace the person "
            "cannot open only while this is on and the workspace is listed",
            "GET …/data-sources/{ds}/move-destinations, move-preview, and moving or asking to "
            "move a data source — offer or accept a workspace the person cannot open only while "
            "this is on and the workspace is listed (404 otherwise)",
        ),
        ui_surfaces=(
            "The Find a workspace tab on Workspaces, and its entry in search",
            "The way in offered to someone with no workspace — on the Dashboard, Workspaces "
            "and My Access",
        ),
        still_allowed=(
            "Asking to join from a link someone shared, and answering every request",
            "Workspaces, their access settings and every request are kept",
        ),
    ),
    # Lets anyone who can sign in into a workspace and onto a provider: when it cannot
    # be read, assume it is off, and nobody is let in.
    "playgroundEnabled": FeatureWiring(
        key="playgroundEnabled",
        posture="security",
        server_gates=(
            "POST /playground/join — refused while off",
            "GET /playground — says the Playground is off, and offers nothing",
            "GET /playground/samples, POST /playground/samples/{sample_id} — refused while off",
            "POST /playground/graphs (start a graph for your own data) — refused while off",
            "POST /{ws_id}/versioning/blank-graphs in the Playground — starting a new graph there is refused",
            "GET /playground/models and /playground/models/{id}/template — the semantic layers a member "
            "may build on, and their import templates — refused while off",
            "POST /playground/models/match (with Suggest semantic layers) — scoring the layers on offer "
            "against a file — refused while off",
            "POST /playground/layers, /playground/layers/{id}/share and /playground/layers/{id}/types — "
            "making, sharing and adding types to a semantic layer of your own — refused while off",
            "Editing, publishing, deleting, importing into, exporting and reading the history of a "
            "Playground maker's own semantic layer without the semantic-layer switches — while off, "
            "the org's rules apply to it, and nobody but a platform admin changes it",
        ),
        ui_surfaces=(
            "Playground — in the sidebar, and on the Dashboard and Workspaces, opening it for anyone",
            "Setting the Playground up, on Workspaces, for platform administrators",
            "Start from a sample, under Your experiments in the Playground",
            "Bring your own data and Start a blank graph, under Your experiments (with Version control and "
            "Build lineage from scratch)",
            "Your first steps — the Playground's builder checklist",
            "The Playground chip on a view's header",
            "The blank-graph wizard's way back to a sample or your own data, in the Playground",
        ),
        still_allowed=(
            "People already in the Playground keep their graphs and views; nothing is deleted",
            "Semantic layers of their own are kept, and still read by them and the graphs built on them",
            "Leaving the Playground",
            "Moving an experiment out into a workspace, or asking to — its own semantic layer goes with it",
        ),
        # A Playground graph is a blank, versioned graph: without these it can make nothing.
        depends_on=("versioningEnabled", "blankModelsEnabled"),
    ),
    # Preview: the screens are still being built, so it ships OFF, and the gates pass
    # default=False — a definition not seeded yet means off, as on a fresh deployment.
    "workspaceRequestsEnabled": FeatureWiring(
        key="workspaceRequestsEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "POST /workspace-requests — refused while off",
            "PUT /me/workspace-requests/{id} (resubmitting one sent back) — refused while off",
            "Reminders and escalations of requests left waiting pause",
        ),
        ui_surfaces=(
            "Request a workspace — the wizard, from the Playground, Dashboard and Workspaces",
            "Workspace requests — your own, and Workspaces → Requests for platform and org admins",
        ),
        still_allowed=(
            "Requests already sent are kept, and shown again when it is turned back on",
            "Through the API: reading, withdrawing and answering requests already sent",
            "Workspaces made from a request keep everything; nothing is deleted",
        ),
    ),
    # Preview, like workspace requests: it ships OFF and the gate passes default=False.
    "dataRequestsEnabled": FeatureWiring(
        key="dataRequestsEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "POST /admin/workspaces/{ws_id}/data-requests — refused while off",
            "Reminders and escalations of requests left waiting pause",
        ),
        ui_surfaces=(
            "Ask for data — the wizard, from a workspace's Data → Sources and its Overview",
            "Data requests — a workspace's Data → Sources, and Workspaces → Requests for platform and org admins",
        ),
        still_allowed=(
            "Requests already sent are kept, and shown again when it is turned back on",
            "Through the API: reading, withdrawing and answering requests already sent",
            "Data sources connected for a request are kept; nothing is deleted",
        ),
    ),
    # ── Notifications ──────────────────────────────────────────────────────────
    "announcementsEnabled": FeatureWiring(
        key="announcementsEnabled",
        posture="capability",
        server_gates=("GET /announcements — serves an empty list when off",),
        # Deliberately no UI surface: the server withholds the content, so there is nothing
        # for the client to hide. Enforcing it twice would only add a way to disagree.
        ui_surfaces=(),
        still_allowed=(
            "Announcements are hidden, not deactivated — turning this back on restores them",
        ),
    ),
    # Preview, like data requests: it ships OFF and every gate passes default=False.
    "conversationsEnabled": FeatureWiring(
        key="conversationsEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "POST /discussions/subjects/{type}/{id} — asking is refused while off",
            "POST /discussions/{id}/messages, PATCH /discussions/{id}/messages/{mid} — replying and editing",
            "PUT /discussions/subjects/{type}/{id}/watch, PUT /discussions/{id}/me (following) — watching",
            "PUT /admin/workspaces/{ws_id}/data-sources/{ds_id}/contacts — naming data contacts "
            "(open while this or dataSourceMetadataEnabled is on)",
            "Watcher notices, reminders and escalations pause (deleted messages are still blanked after 30 days)",
        ),
        ui_surfaces=(
            "Questions — the view header, the Explorer preview, a data source's Questions tab and Watch",
            "Ask about this — a canvas node's menu; question marks on canvas rows",
            "Question counts on view and data source cards",
            "Who to ask and Data contacts — a view's About sheet, a data source's Overview",
            "Profiles — /me/profile and /people/{id}, links from people's names, the menu under your avatar, "
            "your account settings, the command palette",
            "Conversations and Watching — your profile; the Inbox's All conversations",
            "Analytics — the Collaboration tab's figures, and its findings on the Overview",
        ),
        still_allowed=(
            "Conversations already started are kept, and shown again when it is turned back on",
            "Through the API: reading them, marking read, muting, unfollowing, unwatching, closing and deleting",
            "GET /people/{id} — a person's profile, through the API",
            "Data contacts already named are kept; nothing is deleted",
        ),
    ),
    # ── Data governance ────────────────────────────────────────────────────────
    "graphExportEnabled": FeatureWiring(
        key="graphExportEnabled",
        posture="capability",
        server_gates=(
            "GET /graphs/{id}/exports/plan and /stream — check, then download, a streamed export",
            "GET /graph/export/plan and /stream — the same for a data source without version control",
            "POST /graphs/{id}/exports — start an export job",
            "GET /graphs/{id}/exports/{job}/download — take the file",
            "POST /graph/search/exports and GET /graph/search/exports/{id}/download — write, then "
            "take, every match of a search",
            "POST /graph/member-sets, GET /graph/member-sets/{id}/members and /download — resolve "
            "in full, list, then take everything a set of seeds reaches",
        ),
        ui_surfaces=("Export controls on the canvas and the context-view menu",
                     "Export on a search's matches",
                     "Everything it reaches… on the trace dock, and a search's matches with their "
                     "sources & consumers"),
        still_allowed=(
            "Reading, filtering and tracing every graph in the product",
            "Exports already downloaded are not recalled — this stops NEW ones",
        ),
    ),
    # The preview switch for view versions and for moving views between environments: it gates
    # every surface of both, router-wide on the server. Export views and Import views then decide
    # which directions are allowed, and do nothing while this is off.
    "viewPortabilityEnabled": FeatureWiring(
        key="viewPortabilityEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "Every /views/transfer route — export, inspect, reconcile, import, packages",
            "Every /views/{id}/versions route — history, compare, save, restore",
        ),
        ui_surfaces=(
            "Versions and Export on the view header, the view card menu and the Explorer bulk bar",
            "The 'Import a view' journey in the View wizard, and 'Import view' in the Explorer "
            "and the workspace Views manager",
            "The 'This view' section of the canvas Import / Export menu",
        ),
        still_allowed=(
            "Every view keeps working exactly as it is",
            "Versions keep being recorded, so turning this on shows each view's whole history",
            "Imports already waiting in a draft go live, or are discarded, with their draft",
        ),
    ),
    "viewExportEnabled": FeatureWiring(
        key="viewExportEnabled",
        posture="capability",
        server_gates=(
            "POST /views/transfer/export — build a view file",
            "POST /views/transfer/export/preview — say what an export would write",
            "POST /views/transfer/packages — build a view + data package",
        ),
        ui_surfaces=(
            "Export on the view header, the view card menu and the Explorer bulk bar",
            "'Export view' items in the canvas Import / Export menu",
        ),
        still_allowed=(
            "Reading, editing and versioning every view",
            "Files already downloaded are not recalled — this stops NEW ones",
        ),
        depends_on=("viewPortabilityEnabled",),
    ),
    "viewImportEnabled": FeatureWiring(
        key="viewImportEnabled",
        posture="capability",
        server_gates=(
            "POST /views/transfer/inspect — read an uploaded view file",
            "POST /views/transfer/reconcile — check it against a data source",
            "POST /views/transfer/import — create or update a view from it",
            "POST /views/transfer/packages/inspect and /packages/{id}/data — read a view + data "
            "package, and bring its data into a draft",
        ),
        ui_surfaces=(
            "The 'Import a view' journey in the View wizard",
            "'Import view' buttons in the Explorer and the workspace Views manager, and a view "
            "file dropped on the Explorer",
            "'Update from file' on the view card menu and in the canvas Import / Export menu",
        ),
        still_allowed=("Building views in the wizard", "Exporting views"),
        depends_on=("viewPortabilityEnabled",),
    ),
    # Preview, like conversations: it ships OFF and every gate passes default=False.
    "dataSourceMetadataEnabled": FeatureWiring(
        key="dataSourceMetadataEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "PUT /admin/workspaces/{ws_id}/data-sources/{ds_id}/metadata — description, links and tags",
            "PUT /admin/workspaces/{ws_id}/data-sources/{ds_id}/metadata/trust — sensitivity and status",
            "GET /admin/workspaces/{ws_id}/data-sources/{ds_id}/activity/events — a source's history",
            "PUT /admin/workspaces/{ws_id}/data-sources/{ds_id}/contacts — naming data contacts "
            "(open while this or conversationsEnabled is on)",
        ),
        ui_surfaces=(
            "About this data source — a data source's Overview, with its edit and status forms",
            "Trust badges — the data source drawer, the Sources grid and a view's Built on",
            "Tags and the filter bar — the Sources grid; description and tags in the search palette",
            "Activity — a data source's history tab",
        ),
        still_allowed=(
            "Reading a source's details (GET …/metadata), with nothing editable",
            "Details already written stay on every data source and view read; nothing is deleted",
        ),
    ),
    "blankModelsEnabled": FeatureWiring(
        key="blankModelsEnabled",
        posture="capability",
        server_gates=(
            "POST /blank-graphs — provision a lineage model with no data source",
            "GET /playground/samples, POST /playground/samples/{sample_id} — a sample is a blank model",
            "POST /playground/graphs — a graph started for your own data is a blank model",
        ),
        ui_surfaces=(
            "Blank-model option in the View wizard",
            "'Start from scratch' on the canvas empty state",
            "Start from a sample, in the Playground",
        ),
        still_allowed=(
            "Every blank model already built keeps working and stays editable",
            "Building views on top of real data sources",
        ),
        # It provisions a versioned graph, so version control has to be on for it to mean anything.
        depends_on=("versioningEnabled",),
    ),
    # The server half STRIPS rather than refuses, and that is the honest
    # enforcement for this flag: the canvas rewrites the whole
    # referenceLayout on every gesture, so a payload still carrying a sort
    # mode from before the switch was thrown is the normal case. Refusing
    # it would 403 someone for dragging a node.
    "nodeSortingEnabled": FeatureWiring(
        key="nodeSortingEnabled",
        posture="capability",
        server_gates=(
            "view_repo._gate_node_ordering — strips nodeSortMode / orderKey / "
            "defaultNodeSortMode from every view-layout write",
        ),
        ui_surfaces=(
            "Per-layer sort menu on the Context View canvas",
            "Drag-to-reorder and the nudge-reorder context menu in a draft",
        ),
        still_allowed=(
            "Orders already saved on a view render exactly as curated — this "
            "removes the controls, it does not disturb anything published",
            "Every other canvas edit: adding, moving and removing nodes",
        ),
    ),
    # ── Semantic layers ────────────────────────────────────────────────────────
    "semanticLayerEditMode": FeatureWiring(
        key="semanticLayerEditMode",
        posture="capability",
        server_gates=(
            "POST /admin/ontologies — create",
            "PUT /admin/ontologies/{id} — update",
            "DELETE /admin/ontologies/{id} — delete",
            "POST /admin/ontologies/{id}/restore",
            "POST /admin/ontologies/{id}/new-version",
            "POST /admin/ontologies/import and /{id}/import — importing IS editing",
            "POST /admin/ontologies/{id}/approve — approving a workspace's layer for everyone",
        ),
        ui_surfaces=(
            "Create / Edit / Delete controls on the semantic layer pages",
            "The layer editor is read-only",
        ),
        still_allowed=("Publishing", "Cloning", "Exporting", "Reading every layer",
                       "A Playground maker's own layers, which they edit whatever this says"),
    ),
    "semanticLayerCreation": FeatureWiring(
        key="semanticLayerCreation",
        posture="capability",
        server_gates=(
            "POST /admin/ontologies — create",
            "POST /admin/ontologies/{id}/clone — a clone is a new layer",
            "POST /admin/ontologies/import — import as a new layer",
        ),
        ui_surfaces=(
            "New semantic layer, Clone and Import as new on the semantic layer pages",
            "Create from graph in the onboarding wizard",
        ),
        still_allowed=("Changing, versioning and publishing existing layers", "Exporting",
                       "Reading every layer",
                       "A Playground member making layers of their own in the Playground"),
        # No depends_on: cloning makes a layer while editing is off, so this still means
        # something then.
    ),
    "semanticLayerImportEnabled": FeatureWiring(
        key="semanticLayerImportEnabled",
        posture="capability",
        server_gates=(
            "POST /admin/ontologies/import — import as a new layer",
            "POST /admin/ontologies/{id}/import — import into an existing layer",
        ),
        ui_surfaces=("Import button on the semantic layer pages",),
        still_allowed=("Editing layers in the UI editor", "Exporting",
                       "A Playground maker importing into their own layer, or starting one from a layer file"),
        # An import rewrites a layer's content, so it is a form of editing: it also answers to
        # the edit gate. Without this, "semantic layers are read-only" would be false the moment
        # someone uploaded a file — the exact hole these flags exist to close.
        depends_on=("semanticLayerEditMode",),
    ),
    "semanticLayerExportEnabled": FeatureWiring(
        key="semanticLayerExportEnabled",
        posture="capability",
        server_gates=("GET /admin/ontologies/{id}/export — download the definition as JSON",),
        ui_surfaces=("Export button on the semantic layer pages",),
        still_allowed=("Reading and editing layers in the UI",
                       "A Playground maker exporting their own layers"),
    ),
    "semanticLayerAutoSuggest": FeatureWiring(
        key="semanticLayerAutoSuggest",
        posture="capability",
        server_gates=("POST /admin/ontologies/suggest — score layers against a graph",
                      "POST /playground/models/match — score the Playground's layers against a file"),
        ui_surfaces=(
            "Suggest-from-graph step in the onboarding and data-source wizards",
            "Match percentages when choosing a layer",
        ),
        still_allowed=("Choosing a layer by hand", "Building a layer from scratch"),
    ),
    "semanticLayerVersionHistory": FeatureWiring(
        key="semanticLayerVersionHistory",
        posture="capability",
        server_gates=(
            "GET /admin/ontologies/{id}/versions — the version list",
            "GET /admin/ontologies/{id}/audit — the audit trail",
        ),
        ui_surfaces=("History and audit tabs on a semantic layer",),
        still_allowed=(
            "History is hidden, not deleted — every version is retained and returns when "
            "this is switched back on",
            "A Playground maker reading the history of their own layers",
        ),
    ),
    "semanticLayerNonAdminEditing": FeatureWiring(
        key="semanticLayerNonAdminEditing",
        # SECURITY: this widens who may write. If we cannot read it, we must assume the
        # admin's intent was the narrower world — admins only.
        posture="security",
        server_gates=(
            "Every semantic-layer write (create, update, delete, restore, new-version, "
            "publish, clone, import, approve) — a non-admin is refused unless this is on",
        ),
        ui_surfaces=("Edit controls are hidden from non-admins on the semantic layer pages",),
        still_allowed=("Admins can always manage layers", "Everyone can read layers",
                       "A Playground maker manages their own layers whatever this says"),
        depends_on=("semanticLayerEditMode",),
    ),
    # ── Experimental ─────────────────────────────────────────────────────────────
    "toursEnabled": FeatureWiring(
        key="toursEnabled",
        posture="capability",
        # Preview: ships OFF, and the both-halves reference rule is relaxed for
        # experimental flags. The tour is entirely client-side — no server
        # gate, and none is owed: a tour renders guidance the user could read
        # anyway, so there is no request for a server to refuse.
        #
        # The UI surfaces were previously left empty, which made `wired` False
        # and had the admin page report a flag it renders as "not implemented"
        # — the registry under-reporting itself, which is the same class of
        # error as it over-reporting. They are listed because they exist.
        stage="experimental",
        server_gates=(),
        ui_surfaces=(
            "Tour overlay and launcher in the app shell",
            "'Take a tour' entries in the Help panel and Getting Started hub",
            "Tour buttons embedded in the docs",
        ),
        still_allowed=(
            "The Help panel and every guide stay available whether tours are on or off",
        ),
    ),
    "canvasLayerFoldEnabled": FeatureWiring(
        key="canvasLayerFoldEnabled",
        posture="capability",
        # Preview, and client-side only: folding decides how the columns are
        # LAID OUT, so there is no request for a server to refuse — the same
        # position as toursEnabled.
        stage="experimental",
        server_gates=(),
        ui_surfaces=(
            "Fold button in the Context View layer strip",
            "Layers folded into spines to fit the canvas",
        ),
        still_allowed=(
            "Every layer stays on the canvas at full width, and the canvas scrolls sideways",
            "A line to a layer scrolled out of sight still shows, as a ghost at the canvas edge",
            "Folding a single layer by hand from its header",
        ),
    ),
    "canvasLineageRollupEnabled": FeatureWiring(
        key="canvasLineageRollupEnabled",
        posture="capability",
        # Retired. Where an unloaded lineage end sits is how the canvas tells
        # lineage inside the view from lineage that leaves it, so it is no
        # longer optional: switched off, in-view partners read as outside.
        # The definition goes in a later release.
        stage="deprecated",
    ),
    "placementContractEnabled": FeatureWiring(
        key="placementContractEnabled",
        posture="capability",
        # Preview: ships OFF. It changes HOW a view's layers are filled, not whether a
        # feature is offered, so every read passes default=False rather than
        # fail_safe_default: a flag that cannot be found means today's placement, never
        # the preview — the same answer the browser's seed gives.
        stage="experimental",
        server_gates=(
            "POST /graph/assignments/compute — places with the shared placement contract",
            "View-scoped import — a new top-level entity is pinned to a layer only where the "
            "contract would place it elsewhere",
            "POST /views and PUT /views/{id}/layout — a new or changed layer rule that can "
            "never match is refused",
        ),
        ui_surfaces=(
            "Context View columns, trace overlay lanes and search-hit layer badges",
            "The View wizard's preview and assignment tree, and Layer Studio",
            "Build Mode and rail create pin a layer only where the contract would place the "
            "entity elsewhere",
        ),
        still_allowed=(
            "Saved views are not rewritten — turning this off restores today's placement",
            "Layer rules already saved keep loading, even ones that can never match",
            "View-scoped export and scoped replace keep today's rules",
            "Search's Layer filter places by the shared rule either way",
        ),
    ),
    "viewMembershipEnabled": FeatureWiring(
        key="viewMembershipEnabled",
        posture="capability",
        # Preview: ships OFF, and every read passes default=False — a flag that cannot be read
        # means no Narrow, the same answer the browser's seed gives.
        stage="experimental",
        server_gates=(
            "POST /graph/members — resolves a scope: seeds, what is inside them, their sources "
            "and consumers",
            "POST /graph/members/plan — previews what a list view would hold",
            "POST /views/from-members — makes a list view of a narrowing",
            ("GET/PUT /views/{id}/membership, POST /views/{id}/membership/members and "
             "/views/{id}/membership/refresh — a list view's members and its updates"),
            ("GET /views/{id}/subsets — with searchViewsEnabled, either lists a view's subsets "
             "(a list view that follows it is one)"),
        ),
        ui_surfaces=(
            "Context View: Narrow… on a selection, Narrow to this in an entity's right-click "
            "menu, Narrow… on Advanced Search's matches, and the Narrowed chip",
            "Save as view… as a list, from the Narrowed chip, Narrow and search results",
            ("A list view's Auto-updating / Snapshot chip, which reads Updates paused while "
             "this is off"),
        ),
        still_allowed=(
            "Other views, searches, Isolate and traces work as before. Views already made as "
            "lists keep the members they last had (POST /graph/view-members still pages them), "
            "and stop updating until this is on again",
        ),
    ),
    "searchViewsEnabled": FeatureWiring(
        key="searchViewsEnabled",
        posture="capability",
        # Preview: ships OFF, and every read passes default=False — a flag that cannot be read
        # means no subset views, the same answer the browser's seed gives.
        stage="experimental",
        server_gates=(
            "POST /graph/search/view-feed — a page of one layer of a subset view",
            "POST /views/from-search and PUT /views/{id}/search — making and editing subset views",
            ("GET /views/{id}/subsets — with viewMembershipEnabled, either lists a view's "
             "subsets"),
        ),
        ui_surfaces=(
            "Advanced Search: Save as view… on a search's matches",
            "Context View: a subset view's layers and its Subset of chip",
        ),
        still_allowed=(
            "Every other view, search and export works as before; subset views already saved "
            "keep their definition, and say the preview is off instead of listing matches",
        ),
    ),
    # Preview: ships OFF, and the read passes default=False — a flag that cannot be read means
    # no past revisions are opened. Only a read that names one (?asOfSeq=) reads the flag.
    "revisionViewerEnabled": FeatureWiring(
        key="revisionViewerEnabled",
        posture="capability",
        stage="experimental",
        server_gates=(
            "Every /graph read that names a past revision (?asOfSeq=) — the canvas, its nodes, "
            "edges, children and rollups as they were then",
        ),
        ui_surfaces=(
            "Reviews → History: Open on canvas, Compare with now, Compare with… and Copy link on a "
            "revision, the month picker, and two revisions compared",
            "The canvas: the past-revision banner, its ?rev= link, and a comparison highlighted",
        ),
        still_allowed=(
            "Every read of the graph as it is now, and every draft",
            "History: each revision's changes, and Undo and Restore for the people who can publish",
            "The change lists of drafts, revisions and reviews",
        ),
        depends_on=("versioningEnabled",),
    ),
}


def wiring_for(key: str) -> FeatureWiring | None:
    return FEATURE_WIRING.get(key)


def wiring_payload(key: str) -> dict:
    """The facts, in the shape the API and the admin page speak (camelCase).

    ONE function, because there are two callers and they must not disagree: the live API
    (`feature_registry_repo._row_to_definition`) and the offline fallback the frontend bundles
    (`scripts/export_features_fallback.py`). The exporter had its own copy of this projection,
    it was never updated, and so the bundled fallback went on hard-coding `implemented: false`
    for every flag — which is how the page can render "12 switches are not enforced" while the
    server enforces all twelve. Same bug as the column, one layer out.
    """
    w = FEATURE_WIRING.get(key)
    return {
        "stage": w.stage if w else "active",
        "implemented": bool(w.wired) if w else False,
        "enforcedServerSide": bool(w.enforced_server_side) if w else False,
        "posture": w.posture if w else "capability",
        "serverGates": list(w.server_gates) if w else [],
        "uiSurfaces": list(w.ui_surfaces) if w else [],
        "stillAllowed": list(w.still_allowed) if w else [],
        "dependsOn": list(w.depends_on) if w else [],
    }


def fail_safe_default(key: str) -> bool:
    """The `default=` every gate for `key` must pass. One place, so two gates on the same flag
    cannot disagree about which way it fails."""
    w = FEATURE_WIRING.get(key)
    return w.fail_safe_default if w else True
