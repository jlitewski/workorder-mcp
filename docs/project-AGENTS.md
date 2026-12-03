# Project Agent Instructions

## Workorders

This project uses the `workorder` MCP server for task tracking. The database is
project-local at `.agents/workorders.sqlite`.

- Use `listGroups` and `listWorkorders` before creating duplicates.
- Create a workorder for non-trivial features, bugs, chores, and follow-up work.
- Use `updateWorkorder` to move work through `open`, `in_progress`, `blocked`,
  `done`, or `cancelled`.
- Use `addObservation` for durable context that another task or agent will need
  later. Link related workorders when applicable.
- Fetch `getWorkorder`, `getGroupDesc`, observations, and history only when
  their detail is needed.
- Use pagination for large lists.
- Do not query or edit the SQLite database directly.
