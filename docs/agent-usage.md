# Agent Usage Guide

Use the `workorder` MCP server for task tracking instead of keeping large task
lists in conversation context.

## Core rules

1. Start with compact discovery:
   - `listGroups`
   - `listWorkorders`
2. Fetch long content only when needed:
   - `getGroupDesc`
   - `getWorkorder`
   - `getWorkorderHistory`
   - `listObservations`
3. Keep descriptions concise. Put cross-task context in observations.
4. Update status as work progresses rather than only at the end.
5. Prefer `completeWorkorder` over a bare `done` update when closing leaves evidence.
6. Use pagination instead of requesting large lists.
7. Do not edit or query the SQLite database directly; use the tools.

## Starting work

If the relevant group already exists, use it. Create a group only when no
existing group fits:

```text
createGroup(
  name="Authentication",
  brief="Authentication and session management."
)
```

Create the workorder with the appropriate kind:

```text
createWorkorder(
  group="Authentication",
  title="Fix refresh-token rotation",
  brief="Expired refresh tokens are accepted once after rotation.",
  description="Reproduction details and expected behavior...",
  kind="bug",
  priority=1,
  tags=["auth", "security"]
)
```

For an audit or scout import, create the whole list atomically:

```text
createWorkorders(
  group="Authentication",
  items=[
    {"title": "Fix refresh-token rotation", "brief": "...", "kind": "bug"},
    {"title": "Reject expired sessions", "brief": "...", "kind": "bug"}
  ]
)
```

Either all items are created or none is; IDs come back in input order.

## Finding work

Use summaries first:

```text
listWorkorders(status="open", kind="bug", limit=20)
```

Recommended discovery patterns:

```text
listWorkorders(sort="priority", status="open")
listWorkorders(query="refresh token")
listWorkorders(tags=["auth"])
listWorkorders(status="done", closed_after="2026-12-01T00:00:00Z")
```

With a query, the default order is BM25 relevance. Without one, the default is
newest activity first (feed order). Pass `sort="updated"` to keep activity order
with a query, or `sort="priority"` / `sort="id"` for a planned queue. A query
matches workorders containing every term, in any position, and relevance needs
at least one term of at least three characters.

Fetch a full workorder only after selecting one:

```text
getWorkorder(workorder_id="A-3")
```

## Recording dependencies

Use typed links instead of prose when one task depends on another:

```text
createWorkorder(
  group="Authentication",
  title="Rotate refresh tokens",
  brief="...",
  blocked_by=["A-1"],
  relates_to=["A-6"]
)
```

`getWorkorder` returns `links.blocked_by` with the blocker's current status and
`links.is_blocked`, plus `links.blocks` and `links.relates`. Dependency cycles
are rejected with the cycle path, so a blocker chain always has an end.

## Updating progress

```text
updateWorkorder(
  workorder_id="A-3",
  status="in_progress"
)
```

When the work is done and leaves evidence:

```text
completeWorkorder(
  workorder_id="A-3",
  observation="Verified refresh-token rotation against a 60-second clock skew."
)
```

The status change and observation commit atomically. `completeWorkorder` also
accepts `related_workorder_id` for cross-workorder evidence. Use
`updateWorkorder(status="done")` only when no note is needed. Both paths reject
`done` while the status is `blocked` or an open blocker remains. Move the
workorder to `open`/`in_progress` and complete or remove the blocker first. A
closed workorder always reports `links.is_blocked=false`, even if an old
blocker is still open.

Use `description=""` to clear a description. Omitting a field leaves it
unchanged. Use `clear_priority=true` to remove a priority, and pass `tags=[]`,
`blocked_by=[]`, or `relates_to=[]` to clear those sets.

## Recording cross-task context

If work on one task affects another, add an observation to the affected task
and link the source workorder:

```text
addObservation(
  workorder_id="C-4",
  observation="A-1 introduced the shared parser API and token validation. Reuse those helpers instead of adding another parser.",
  related_workorder_id="A-1"
)
```

Correct an observation when the context changes. Observations cannot be
deleted.

## Inspecting history

Fetch history only when you need to understand how a workorder changed:

```text
getWorkorderHistory(workorder_id="A-3", limit=20)
```

History is append-only. Observation events include the observation ID and
changed field names, not the note text.

## Correcting and archiving

Correct a stale group brief or a mistyped workorder instead of creating a
replacement:

```text
updateGroup(name_or_shorthand="A", brief="Corrected scope.")
updateWorkorder(workorder_id="A-3", title="Corrected title")
```

Archive work that should leave the active backlog without losing its history:

```text
archiveWorkorder(workorder_id="A-3")
archiveWorkorder(workorder_id="A-3", archived=False)
archiveGroup(name_or_shorthand="A")
```

Archived items are hidden from default lists but remain retrievable by ID.
Nothing is hard-deleted. Workorder results include `archived_at` (effective
timestamp), `archived_by` (`"workorder"` or `"group"`), and
`group_archived_at`, so a row hidden by its group is distinguishable from one
archived directly. Archiving freezes content: workorder creation, updates,
completion, group metadata edits, and observation edits against an archived
group or workorder are rejected. Restore the group with
`archiveGroup(..., archived=False)` before editing it.

## Context budget

- Prefer `listGroups` over reading group descriptions.
- Prefer `listWorkorders` over fetching full workorders.
- Mutations already return compact summaries; do not re-fetch everything.
- Request observations and history only for the task currently being worked.
- Use `limit` and `offset` for large result sets.
