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
5. Use pagination instead of requesting large lists.
6. Do not edit or query the SQLite database directly; use the tools.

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
  kind="bug"
)
```

## Finding work

Use summaries first:

```text
listWorkorders(status="open", kind="bug", limit=20)
```

Fetch a full workorder only after selecting one:

```text
getWorkorder(workorder_id="A-3")
```

## Updating progress

```text
updateWorkorder(
  workorder_id="A-3",
  status="in_progress"
)
```

When done:

```text
updateWorkorder(
  workorder_id="A-3",
  status="done"
)
```

Use `description=""` to clear a description. Omitting a field leaves it
unchanged.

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

## Context budget

- Prefer `listGroups` over reading group descriptions.
- Prefer `listWorkorders` over fetching full workorders.
- Request observations and history only for the task currently being worked.
- Use `limit` and `offset` for large result sets.
