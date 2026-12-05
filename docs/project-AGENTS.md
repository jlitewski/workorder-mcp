# Project Agent Instructions

## Workorders

This project uses the `workorder` MCP server for task tracking. The database is
project-local at `.agents/workorders.sqlite`.

- Use `listGroups` and `listWorkorders` before creating duplicates.
- Use `listWorkorders(query=..., tags=..., sort="priority")` to find relevant work.
- Create a workorder for non-trivial features, bugs, chores, and follow-up work.
  Use `createWorkorders` for audit or scout imports.
- Use `updateWorkorder` to move work through `open`, `in_progress`, `blocked`,
  `done`, or `cancelled`.
- Use `completeWorkorder` with an `observation` when closing leaves evidence.
- Use `blocked_by` and `relates_to` for dependencies instead of prose. Do not
  mark a workorder `done` while it is `blocked` or a blocker is still open.
- Use `addObservation` for durable context that another task or agent will need
  later. Link related workorders when applicable.
- Archive stale groups and workorders with `archiveGroup` / `archiveWorkorder`
  instead of deleting them. Archived items are read-only; restore the group
  first if more work is needed.
- Fetch `getWorkorder`, `getGroupDesc`, observations, and history only when
  their detail is needed.
- Use pagination for large lists.
- Do not query or edit the SQLite database directly.
