"""Versioning errors that carry their own HTTP answer.

Each class names its status, the JSON ``detail`` the client reads, and any
headers. Every router maps them the same way: ``versioning._domain_errors``
maps :data:`HTTP_MAPPED` before its other clauses (``BranchNotOpen`` is a
``ValueError``, which that context manager otherwise answers with 404), and
``main.py`` registers a handler for each class, for the routes that do not use
that context manager (provider-backed graph writes, ContextEngine paths).

The module imports nothing, so any versioning module can raise these.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional


class _HttpMapped(Exception):
    status_code: int = 409

    def __init__(self, message: str, detail: Dict[str, Any],
                 headers: Optional[Dict[str, str]] = None):
        super().__init__(message)
        self.detail = {**detail, "message": message}
        self.headers = headers


class BranchNotOpen(_HttpMapped, ValueError):
    """A write, checkpoint, pull or publish reached a draft that is merged,
    abandoned or being published. Its edits could never reach main."""

    def __init__(self, branch_id: str, status: str):
        self.branch_id, self.status = branch_id, status
        super().__init__(f"branch {branch_id} is {status}",
                         {"type": "branch_closed", "status": status, "branchId": branch_id})


class MainWriteForbidden(_HttpMapped, ValueError):
    """A route that writes drafts was handed main. Main changes only by
    publish, merge, revert, restore or an import job."""

    def __init__(self, message: str = "edits go to a draft; main changes only by publishing it"):
        super().__init__(message, {"type": "main_write_forbidden"})


class AccessDenied(RuntimeError):
    """Actor lacks the branch role required for an operation on a draft."""


class DraftNotReadable(AccessDenied):
    """READ_DRAFT (doc 13): the viewer may not read this draft. ``_domain_errors`` answers 404
    "unknown branch", the same as a branch that doesn't exist, so its existence doesn't leak."""


class NotDraftOwner(_HttpMapped, AccessDenied):
    """A write reached someone else's private draft. Only its owner writes it; the people on
    its review may read it, but not write it. To anyone else it is :class:`DraftNotReadable`."""

    status_code = 403

    def __init__(self, branch_id: str, owner: Optional[str]):
        self.branch_id, self.owner = branch_id, owner
        super().__init__(f"draft {branch_id} belongs to {owner}",
                         {"type": "access_denied", "code": "not_draft_owner",
                          "branchId": branch_id, "owner": owner})


class DraftRoleRequired(_HttpMapped, AccessDenied):
    """A write reached a shared draft the actor is not a member of in a role
    that allows it: ``required`` names the role (editor, or maintainer to
    publish, abandon or manage members)."""

    status_code = 403

    def __init__(self, branch_id: str, required: str):
        self.branch_id, self.required = branch_id, required
        super().__init__(f"needs {required} access to shared draft {branch_id}",
                         {"type": "access_denied", "code": "not_owner_or_member",
                          "required": required, "branchId": branch_id})


class SelfReview(_HttpMapped, AccessDenied):
    """PR_REVIEW (doc 13): the person who opened a review approved it, where its data source's
    policy says someone else approves (``drafts_policy``, self-approval off)."""

    status_code = 403

    def __init__(self, pr_id: str):
        self.pr_id = pr_id
        super().__init__(f"whoever opened pr {pr_id} cannot approve it: someone else approves it",
                         {"type": "access_denied", "code": "self_review", "prId": pr_id})


class SelfMerge(_HttpMapped, AccessDenied):
    """The person who opened a review merged it, where its data source's policy says someone else
    merges (``drafts_policy``, self-merge off)."""

    status_code = 403

    def __init__(self, pr_id: str):
        self.pr_id = pr_id
        super().__init__(f"whoever opened pr {pr_id} cannot merge it: someone else merges it",
                         {"type": "access_denied", "code": "self_merge", "prId": pr_id})


class PersonRequired(_HttpMapped, AccessDenied):
    """A service account named as a PR's reviewer, or approving one: its managers would review
    through it, and reviewing is a person's call."""

    status_code = 403

    def __init__(self, message: str):
        super().__init__(message, {"type": "access_denied", "code": "person_required"})


class PublishRequired(_HttpMapped, AccessDenied):
    """A person without ``workspace:datasource:publish`` wrote a versioned graph's main directly
    (a graph route with no draft, or a bulk ingest), in person or with their API key — or asked an
    import to publish itself (``message`` says so)."""

    status_code = 403
    DEFAULT = ("editing the published version needs publish permission; "
               "start a draft to make these edits and send them for review")

    def __init__(self, message: str = DEFAULT):
        super().__init__(message, {"type": "access_denied", "code": "publish_required",
                                   "required": "workspace:datasource:publish"})


class GroupsUnavailable(_HttpMapped, RuntimeError):
    """The actor's groups could not be looked up, and a group decides their
    role on the draft. Never read as "no groups": that would refuse a member."""

    status_code = 503

    def __init__(self):
        super().__init__("couldn't check your groups; try again",
                         {"type": "groups_unavailable", "retryable": True}, {"Retry-After": "2"})


class IneligibleMember(_HttpMapped, RuntimeError):
    """Who was to be added to a draft cannot hold the role: the owner, an unknown user or
    group, a user without the workspace access the role needs, or a service account (409,
    :class:`ServiceAccountMember`). A RuntimeError, so no ``except ValueError`` turns it into a
    404."""

    status_code = 422
    _MESSAGES = {
        "owner": "the draft's owner already has full access",
        "unknown_user": "no such user",
        "unknown_group": "no such group",
        "no_read": "they can't read this workspace's data sources",
        "no_manage": "they can't edit this workspace's data sources, so they can only be a viewer",
        "service_account": "a service account's access is the workspace roles given on its own "
                           "page, under Service accounts",
    }

    def __init__(self, subject_id: str, reason: str):
        self.subject_id, self.reason = subject_id, reason
        super().__init__(f"can't add {subject_id}: {self._MESSAGES[reason]}",
                         {"type": "ineligible_member", "subjectId": subject_id, "reason": reason})


class ServiceAccountMember(IneligibleMember):
    """A draft shared with a service account. 409, as sharing a view, a template or a team with
    one answers."""

    status_code = 409

    def __init__(self, subject_id: str):
        super().__init__(subject_id, "service_account")


class IneligibleOwner(_HttpMapped, RuntimeError):
    """Who a draft was to be handed to can't own it: no such person, not active, a service
    account, or someone who doesn't change this workspace's data sources."""

    status_code = 422
    _MESSAGES = {
        "unknown_user": "no such user",
        "inactive": "their account isn't active",
        "service_account": "a service account doesn't own drafts",
        "no_manage": "they can't edit this workspace's data sources",
    }

    def __init__(self, user_id: str, reason: str):
        self.user_id, self.reason = user_id, reason
        super().__init__(f"can't hand the draft to {user_id}: {self._MESSAGES[reason]}",
                         {"type": "ineligible_owner", "userId": user_id, "reason": reason})


class HeadMoved(_HttpMapped, RuntimeError):
    """An approval named the head the reviewer saw, and the draft has moved on
    since: what they approved is not what would merge."""

    def __init__(self, pr_id: str, head_commit_id: Optional[str]):
        self.pr_id, self.head_commit_id = pr_id, head_commit_id
        super().__init__(f"pr {pr_id} has changed since it was reviewed",
                         {"type": "head_moved", "prId": pr_id, "headCommitId": head_commit_id})


class LockBusy(_HttpMapped, RuntimeError):
    """A graph or draft lock was not granted within the lock timeout."""

    status_code = 503

    def __init__(self, message: str = "the graph is busy; try again", retry_after: int = 2):
        super().__init__(message, {"type": "lock_busy", "retryable": True},
                         {"Retry-After": str(retry_after)})


class RevisionUnsupported(_HttpMapped, NotImplementedError):
    """A read of a past revision this graph or this read can't answer as the graph was then:
    a data source without version control, a fork, or a read that answers from the published
    graph as it is now (search, trace). Never answered from now instead. A
    ``NotImplementedError``, so the routes that answer a provider's missing read with their own
    501 keep doing so."""

    status_code = 501

    def __init__(self, reason: str, message: str):
        super().__init__(message, {"type": "revision_unsupported", "reason": reason})


class RevisionTooFar(_HttpMapped, RuntimeError):
    """A past revision more than ``GRAPHVER_REVISION_REWIND_MAX`` entities behind main's head:
    too far back to draw. Its change list, a comparison and an export still reach it."""

    def __init__(self, as_of_seq: int, head_seq: int, changed: int, limit: int):
        super().__init__(
            f"revision {as_of_seq} is more than {limit} changes behind the published graph",
            {"type": "revision_too_far", "asOfSeq": as_of_seq, "headSeq": head_seq,
             "changed": changed, "limit": limit})


class RevisionReadOnly(_HttpMapped, RuntimeError):
    """A write that named a past revision. History is read, never written: edits go to a draft
    of the published graph."""

    def __init__(self):
        super().__init__("a past revision is read-only: edit a draft of the published graph",
                         {"type": "revision_read_only"})


class ContentionExhausted(LockBusy):
    """Every retry of a write lost to a concurrent writer."""

    def __init__(self, message: str = "the graph is busy; try again", retry_after: int = 2):
        super().__init__(message, retry_after)


class ChangeListBusy(_HttpMapped, RuntimeError):
    """A read of a change list (a page of a draft too large to list, the history calendar) ran
    past ``GRAPHVER_CHANGE_INDEX_STATEMENT_TIMEOUT_MS`` and Postgres cancelled it — or a reader
    waited ``GRAPHVER_CHANGE_LIST_ANSWER_SECS`` for a list still being built, which goes on.
    Answered as a busy store the reader may retry, not as the database being down (the generic
    503)."""

    status_code = 503

    def __init__(self, retry_after: int = 5):
        super().__init__("this list is taking too long to prepare; try again in a moment",
                         {"type": "change_list_busy", "retryable": True},
                         {"Retry-After": str(retry_after)})


class ChangeListFailed(_HttpMapped, RuntimeError):
    """Building a change list failed: one of its statements ran past
    ``GRAPHVER_CHANGE_INDEX_BUILD_STATEMENT_TIMEOUT_MS`` and Postgres cancelled it. Nothing was
    kept, so asking at once would only fail the same way: answered as a failure, not as a list
    still being prepared. The next ask builds it again."""

    status_code = 503

    def __init__(self):
        super().__init__("these changes couldn't be prepared: the database took too long",
                         {"type": "change_list_failed", "retryable": False})


class GraphReadBusy(_HttpMapped, RuntimeError):
    """A read of a graph from Postgres (while FalkorDB holds no version of it) ran past the
    New-version builds' statement limit, and Postgres cancelled it: answered as a busy store the
    reader may retry, so one large graph's reads never hold the connection pool from everyone's."""

    status_code = 503

    def __init__(self, retry_after: int = 2):
        super().__init__("this graph is taking too long to read while it is being prepared; try "
                         "again in a moment",
                         {"type": "graph_read_busy", "retryable": True},
                         {"Retry-After": str(retry_after)})


class JobActive(_HttpMapped, RuntimeError):
    """Another job of the same kind is already running on this branch.
    Same shape as ``BootstrapConflict``'s ``job_active``."""

    def __init__(self, job_id: str, message: str = "a job is already running on this branch"):
        self.job_id = job_id
        super().__init__(message, {"type": "job_active", "jobId": job_id})


class UndoRefused(_HttpMapped, RuntimeError):
    """A bulk property job that can't be undone, and why (``type``): it is published
    (``job_published``, 409), undone already (``already_undone``, 409, the undo's ``jobId``), wrote
    nothing (``nothing_to_undo``, 422), or is an undo itself (``undo_of_undo``, 422)."""

    def __init__(self, code: str, message: str, status_code: int = 409, job_id: Optional[str] = None):
        self.code, self.status_code = code, status_code
        super().__init__(message, {"type": code, **({"jobId": job_id} if job_id else {})})


class CurationAtRisk(_HttpMapped, RuntimeError):
    """A re-sync would treat people's edits on main as drift and undo them."""

    def __init__(self, message: str, last_human_commit: Optional[Dict[str, Any]] = None):
        super().__init__(message, {"type": "curation_at_risk",
                                   "lastHumanCommit": last_human_commit})


class MassDeleteBlocked(_HttpMapped, RuntimeError):
    """A re-sync would delete more of the graph than the configured limit."""

    def __init__(self, deletes: int, limit: int, message: str, live: Optional[int] = None):
        self.deletes, self.limit = deletes, limit
        super().__init__(message, {"type": "mass_delete_blocked", "deletes": deletes,
                                   "live": live, "limit": limit})


class ForkLimit(_HttpMapped, RuntimeError):
    """The graph already has as many live forks as the configured limit."""

    def __init__(self, limit: int):
        self.limit = limit
        super().__init__(f"this graph already has {limit} forks; delete one to fork it again",
                         {"type": "fork_limit", "limit": limit})


class NotAFork(_HttpMapped, RuntimeError):
    """A fork route reached a graph that fork_graph did not mint: a data source's graph, or a
    fork bound to a data source. Those go to the trash and back with their data source. Update
    from parent says why in its own words (``message``): the graph has no parent."""

    def __init__(self, graph_id: str, message: Optional[str] = None):
        self.graph_id = graph_id
        super().__init__(message or f"graph {graph_id} is not a fork; it goes with its data source",
                         {"type": "not_a_fork", "graphId": graph_id})


class ForkUpdateConflicts(_HttpMapped, RuntimeError):
    """Update from parent found fields the fork and its parent both changed, differently, since
    the parent's version the fork reads: a pull's conflicts, and the fork's own value of each
    entity in them (``seeds``) to resolve from. Nothing was written; the update is sent again with
    ``resolutions``."""

    def __init__(self, conflicts, seeds: Dict[str, Any]):
        self.conflicts, self.seeds = list(conflicts), dict(seeds)
        super().__init__(
            f"{len(self.seeds)} item(s) changed both here and in the parent: resolve them, then "
            "update again", {"type": "fork_update_conflicts", "conflicts": self.conflicts,
                             "seeds": self.seeds})


class CrossesUpdate(_HttpMapped, RuntimeError):
    """A revert of a fork's Update from parent, or a restore of the fork to before its latest one.
    An update moves the parent commit the fork reads (``fork_bases``), which no commit of the
    fork's own can move back: what it would write is not what the fork read then."""

    def __init__(self, graph_id: str, commit_id: str):
        self.graph_id, self.commit_id = graph_id, commit_id
        super().__init__("This crosses an update from the parent, which a revert or restore can't "
                         "take back: fork again from that point instead.",
                         {"type": "crosses_update", "graphId": graph_id, "commitId": commit_id})


class ResolutionsWithoutConflict(_HttpMapped, RuntimeError):
    """Update from parent was sent resolutions for entities it found in no conflict (``ids``). A
    resolution settles a conflict the update raised, and writes nothing else. Nothing was
    written."""

    status_code = 422

    def __init__(self, ids):
        self.ids = sorted(ids)
        super().__init__(f"{len(self.ids)} resolution(s) settle no conflict of this update: send "
                         "resolutions only for what it answered in conflict",
                         {"type": "resolutions_without_conflict", "ids": self.ids})


class ForkNotUpToDate(_HttpMapped, RuntimeError):
    """A fork's review reached its merge while its parent has changes the fork has not taken in:
    a fork merges only up to date with its parent, as a draft publishes only up to date with
    ``main``. ``behind``: the entities the parent changed since (as the fork's listing counts them,
    no further than ``GRAPHVER_FORK_REWIND_MAX``)."""

    def __init__(self, graph_id: str, behind: int):
        self.graph_id, self.behind = graph_id, behind
        super().__init__("This fork's parent has changed since the fork last took its changes: "
                         "update from parent first.",
                         {"type": "not_up_to_date", "reason": "parent_moved", "behind": behind,
                          "graphId": graph_id})


class LiveForks(_HttpMapped, RuntimeError):
    """The graph still has live forks, which read its history."""

    def __init__(self, graph_id: str, forks: int):
        self.graph_id, self.forks = graph_id, forks
        super().__init__(f"{forks} live fork(s) read graph {graph_id}; delete them first",
                         {"type": "live_forks", "graphId": graph_id, "forks": forks})


class ForkNotRestorable(_HttpMapped, RuntimeError):
    """A trashed fork cannot come back: its purge is queued (``purging``), or its parent is
    gone (``parent_deleted``)."""

    def __init__(self, graph_id: str, reason: str):
        self.graph_id, self.reason = graph_id, reason
        super().__init__(f"fork {graph_id} cannot be restored: {reason}",
                         {"type": "fork_not_restorable", "graphId": graph_id, "reason": reason})


class GraphMoved(_HttpMapped, RuntimeError):
    """A data source's move found its versioned graph in neither the workspace it moves from nor
    the one it moves to: another move of the source got there first."""

    def __init__(self, graph_id: str):
        self.graph_id = graph_id
        super().__init__(f"graph {graph_id} has been moved to another workspace by another request",
                         {"type": "graph_moved", "graphId": graph_id})


class ProjectionNotAdopted(_HttpMapped, RuntimeError):
    """A projection move reached a key the platform has not adopted: the graph is unpinned
    (``unpinned``), or still projects into the customer's own FalkorDB graph (``customer_key``),
    which a move must never write or drop (doc 14 L2 moves owned keys only)."""

    def __init__(self, reason: str, message: str = "", **extra: Any):
        self.reason = reason
        super().__init__(message or f"this graph's projection cannot be moved: {reason}",
                         {"type": "projection_not_adopted", "reason": reason, **extra})


class ProjectionAlreadyAdopted(_HttpMapped, RuntimeError):
    """Adopt (doc 17) reached a graph that already projects into a key the platform owns: there
    is no customer's key to leave behind."""

    def __init__(self, key: str):
        self.key = key
        super().__init__(f"this graph already projects into a platform key ({key})",
                         {"type": "already_adopted", "key": key})


class ProjectionPassInFlight(_HttpMapped, RuntimeError):
    """Adopt (doc 17) reached a graph a projection pass is writing: the pass would go on writing
    the customer's key after the pin swapped. 409 ``lock_busy``: adopt it once the pass is done."""

    def __init__(self, graph_id: str):
        self.graph_id = graph_id
        super().__init__("a projection pass is writing this graph's key; try again once it is done",
                         {"type": "lock_busy", "retryable": True})


class ProjectionKeyInUse(_HttpMapped, RuntimeError):
    """The FalkorDB key a projection move targets already holds another graph's projection.
    Same type as ``BootstrapConflict``'s ``graph_key_in_use``."""

    def __init__(self, provider_id: str, key: str):
        self.provider_id, self.key = provider_id, key
        super().__init__(f"FalkorDB graph {key} on {provider_id} is already in use",
                         {"type": "graph_key_in_use", "providerId": provider_id, "key": key})


class ProjectionKeyInvalid(_HttpMapped, RuntimeError):
    """A projection move named a key that is neither this graph's own platform key
    (``gvp_<graphId>{<tag>.<n>}``) nor one of its retired keys."""

    status_code = 422

    def __init__(self, key: str):
        self.key = key
        super().__init__(f"{key} is not a FalkorDB key this graph can move to",
                         {"type": "invalid_target_key", "key": key})


class AmbiguousSpelling(_HttpMapped, RuntimeError):
    """A customer's graph spells one of history's types more than one way (``table`` and
    ``Table``, both holding nodes), and nothing recorded which is its own: the projector can't
    tell which to write, and what is brought into history from one would be written back as a
    copy under the other. ``spelled`` maps each such type to its spellings."""

    def __init__(self, spelled: Dict[str, Any]):
        self.spelled = {t: sorted(s) for t, s in spelled.items()}
        ways = "; ".join(f"{t} as {' and '.join(s)}" for t, s in sorted(self.spelled.items()))
        super().__init__(
            f"The graph spells a type history holds as one more than one way ({ways}). Keep one "
            "spelling of each in the graph, relabelling or removing the other's nodes.",
            {"type": "spelled_two_ways", "spelled": self.spelled})


class NotAnEdge(_HttpMapped, ValueError):
    """An edge update or delete named an id that, on that branch, names an item and no edge:
    refused rather than the item be changed or deleted as if it were the edge."""

    status_code = 422

    def __init__(self, ids):
        self.ids = sorted(ids)
        super().__init__(f"Not a connection: {', '.join(self.ids[:5])} — an item has that id.",
                         {"type": "invalid_patch"})


class AmbiguousUrn(_HttpMapped, ValueError):
    """A save named an entity by a urn that several live entities carry: which one it meant can't
    be told, so nothing is written rather than the wrong one changed."""

    status_code = 422

    def __init__(self, urns):
        self.urns = sorted(urns)
        super().__init__(
            f"{', '.join(self.urns[:5])} names more than one item here — refer to it by its id.",
            {"type": "ambiguous_urn", "urns": self.urns})


class EntityExists(_HttpMapped, ValueError):
    """A create named an id a live entity already holds: refused rather than that entity be
    silently replaced — or an edge turned into a node, or the other way round."""

    def __init__(self, ids, refs: Optional[Dict[str, str]] = None):
        self.ids = sorted(ids)
        named = [(refs or {}).get(i, i) for i in self.ids]
        super().__init__(f"{', '.join(named[:5])} already exists — it can be edited, not created.",
                         {"type": "entity_exists", "ids": self.ids, "refs": named})


class UniqueViolation(_HttpMapped, RuntimeError):
    """A publish would leave two live nodes of a type with the same value in a field the type
    keeps unique: refused, naming each value and who carries it (the first 100, and how many)."""

    def __init__(self, violations):
        self.violations = list(violations)
        first = self.violations[0] if self.violations else {}
        super().__init__(
            f"{first.get('field')} '{first.get('value')}' is carried by {len(first.get('entities') or [])} "
            f"{first.get('type')} entities — a unique field's value can be on one only.",
            {"type": "unique_violation", "violations": self.violations[:100],
             "total": len(self.violations)})


class FieldViolation(_HttpMapped, RuntimeError):
    """A publish would give entities or relationships property values their type's fields refuse
    — not of the field's type, not one of its allowed values — or leave a required field without
    one: refused, naming each entity or relationship, field and value (the first 100), how many in
    all (``total``), and per entity or relationship type (``entityKind``), field and rule how many
    and which (``byField``: ``count``, and ``ids`` as a bulk property job names them, up to 20,000,
    ``idsComplete`` when that is all). ``found``: the publish's :class:`~.ontology.FieldFindings`."""

    def __init__(self, found):
        self.violations = list(found.examples)
        first = self.violations[0] if self.violations else {}
        n = found.total
        super().__init__(
            f"{n} {'value breaks' if n == 1 else 'values break'} the fields their types define — "
            f"{first.get('name') or first.get('entity_id')}: {first.get('reason')}",
            {"type": "field_violation", "violations": self.violations[:100], "total": n,
             "byField": found.by_field()})


class EdgeEndsMissing(_HttpMapped, ValueError):
    """An edge create named no source or no target: stored, it would read as a node."""

    status_code = 422

    def __init__(self, ids):
        self.ids = sorted(ids)
        super().__init__(f"A connection needs both its ends: {', '.join(self.ids[:5])}.",
                         {"type": "invalid_patch", "ids": self.ids})


class GraphNotWritable(_HttpMapped, RuntimeError):
    """A content write reached a graph that is not live: editing is paused (``frozen``), or it is
    in the trash (``trashed``) or being permanently deleted (``purging``). A state a later schema
    stores that this code has no words for is refused the same way. Not a ``ConcurrencyError``,
    which answers 'integrity', nor a ``ValueError``, which answers 404."""

    _MESSAGES = {
        "frozen": "Editing is paused on this graph. A publisher can resume it from the data "
                  "source's Version control tab. Your change was not saved.",
        "trashed": "This graph is in the trash. Restore its data source to change it.",
        "purging": "This graph is being permanently deleted.",
    }

    def __init__(self, state: str):
        self.state = state
        super().__init__(self._MESSAGES.get(state, "This graph can't be changed right now."),
                         {"type": "graph_not_writable", "state": state, "reason": state,
                          "retryable": False})


class VersionConflict(_HttpMapped, RuntimeError):
    """A compare-and-set named a version of ``resource`` that is no longer current."""

    def __init__(self, resource: str, current: int):
        self.resource, self.current = resource, current
        super().__init__(f"the {resource} has changed since you loaded it; reload and try again",
                         {"type": "version_conflict", "resource": resource,
                          "currentVersion": current})


class StagedChangesUnsaved(_HttpMapped, RuntimeError):
    """A draft's level or members could not change: what ``actors`` staged, who would lose it, could
    not be committed first (it clashes with what is already in the draft). Nothing about the draft's
    access changed; what the others staged was saved."""

    status_code = 409

    def __init__(self, actors):
        self.actors = list(actors)
        super().__init__(
            "Unsaved edits of " + ", ".join(self.actors) + " clash with the draft and could not be "
            "saved first. They can save them (settling the clash), or discard them, then try again.",
            {"type": "staged_changes_unsaved", "actors": self.actors})


class ReviewRequired(_HttpMapped, RuntimeError):
    """A draft was published directly where its data source's policy says nobody merges their own
    changes (``drafts_policy``, self-merge off): a direct publish is its publisher's own merge.
    Open a review, and someone else merges it."""

    status_code = 409

    def __init__(self, branch_id: str):
        self.branch_id = branch_id
        super().__init__("this data source publishes drafts through a review that someone else "
                         "merges: open a review instead", {"type": "review_required", "branchId": branch_id})


class DraftPruned(_HttpMapped, RuntimeError):
    """A read of a closed draft's changes after they were removed. A merged or abandoned draft keeps
    them for the retention window (Keep closed drafts' changes for, ``drafts.keepClosedDays``: Admin →
    Versioned graphs → Settings → Drafts & history);
    after it, only the draft's record stays: its name, owner, commits and review. A merged draft's
    changes are in ``main``, in the commit it landed as."""

    status_code = 410

    def __init__(self, branch_id: str, pruned_at: str):
        self.branch_id, self.pruned_at = branch_id, pruned_at
        super().__init__(
            "This draft is closed, and its changes were removed after the retention period. A "
            "published draft's changes are in the published graph, in the commit it landed as.",
            {"type": "draft_pruned", "branchId": branch_id, "prunedAt": pruned_at})


class DecisionConflict(_HttpMapped, RuntimeError):
    """Deciding a change would reverse a decision already made on one it takes with it (accepting
    a new edge accepts the new entities it joins): say so, and do it only when asked again."""

    def __init__(self, overrides: List[Dict[str, Any]], count: int):
        self.overrides, self.count = overrides, count
        super().__init__(f"{count} change(s) it takes with it were decided otherwise",
                         {"type": "decision_conflict", "overrides": overrides, "count": count})


class ReviewIncomplete(_HttpMapped, RuntimeError):
    """What is accepted needs a change that is not: merged without it, the draft's changes would
    not hold together (a new edge without the new entity it joins)."""

    def __init__(self, needs: List[str], count: int):
        self.needs, self.count = needs, count
        super().__init__(f"{count} change(s) the accepted ones need are not accepted",
                         {"type": "review_incomplete", "needs": needs, "count": count})


class ChangesRejected(_HttpMapped, RuntimeError):
    """A review with rejected changes merges what is accepted, never all of it."""

    def __init__(self, count: int):
        self.count = count
        super().__init__(f"{count} change(s) of this review were rejected: merge what is accepted",
                         {"type": "changes_rejected", "count": count})


class DraftMoved(_HttpMapped, RuntimeError):
    """What a person chose from a draft's changes was chosen from a version of it that has since
    moved on: what they saw is not what would change."""

    def __init__(self, branch_id: str, head_commit_id: Optional[str]):
        self.branch_id, self.head_commit_id = branch_id, head_commit_id
        super().__init__("This draft changed since you looked at it: look again, then try again",
                         {"type": "draft_moved", "branchId": branch_id, "headCommitId": head_commit_id})


class ChangesRequested(_HttpMapped, RuntimeError):
    """A reviewer sent the review back for changes: it merges once the draft changes, or once they
    withdraw the request."""

    def __init__(self, pr_id: str, by: str):
        self.pr_id, self.by = pr_id, by
        super().__init__("A reviewer asked for changes: this review merges once the draft changes",
                         {"type": "changes_requested", "prId": pr_id, "by": by})


class NothingAccepted(_HttpMapped, RuntimeError):
    """Merge accepted, with nothing accepted (or every acceptance stale)."""

    def __init__(self):
        super().__init__("No change of this review is accepted yet", {"type": "nothing_accepted"})


class PartialMergeUnsupported(_HttpMapped, RuntimeError):
    """Accepting changes one by one, and merging only those, where it cannot be done: a fork's
    review (it merges committed history as a whole), a review too large to list, or a draft that
    must pull the latest first."""

    status_code = 422

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message, {"type": "partial_merge_unsupported", "reason": reason})


HTTP_MAPPED = (BranchNotOpen, MainWriteForbidden, NotDraftOwner, DraftRoleRequired, SelfReview,
               PersonRequired, GroupsUnavailable, IneligibleMember, ServiceAccountMember, HeadMoved,
               LockBusy, ChangeListBusy, ChangeListFailed, GraphReadBusy, RevisionUnsupported, RevisionTooFar, RevisionReadOnly,
               JobActive, UndoRefused, CurationAtRisk, MassDeleteBlocked, ForkLimit, NotAFork, LiveForks,
               ForkNotRestorable, GraphMoved, ProjectionNotAdopted, ProjectionAlreadyAdopted,
               ProjectionPassInFlight, ProjectionKeyInUse,
               ProjectionKeyInvalid, PublishRequired, GraphNotWritable, VersionConflict,
               AmbiguousSpelling, NotAnEdge, StagedChangesUnsaved, SelfMerge, ReviewRequired,
               IneligibleOwner, ForkUpdateConflicts, ResolutionsWithoutConflict, ForkNotUpToDate,
               CrossesUpdate, AmbiguousUrn, EntityExists, EdgeEndsMissing, UniqueViolation,
               FieldViolation, DraftPruned, DecisionConflict, ReviewIncomplete, ChangesRejected, NothingAccepted,
               PartialMergeUnsupported, ChangesRequested)
