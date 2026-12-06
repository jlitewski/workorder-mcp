# workorder-mcp

Repository-local workorder tracking for coding agents over the Model Context
Protocol.

Each project stores its workorders in:

```text
<project-root>/.agents/workorders.sqlite
```

The project root is found by walking upward from the server process's current
working directory to the nearest directory containing `.git` or an
`.agents/workorders.sqlite` database. If neither marker exists, the current
working directory is used.

A fresh project without Git starts from the current directory on first run.
After the database exists, launches from nested directories resolve back to that
project root. The search stops before the user's home directory, so a global
`~/.agents` directory or a dotfiles Git repository cannot capture unrelated
projects.

## Features

- Named workorder groups with generated shorthands: `A`, `B`, ... `Z`, `AA`,
  `AB`, ...
- Per-group workorder IDs such as `A-1`, `A-2`, and `B-1`
- Workorder kinds: `feature`, `bug`, `task`, `chore`
- Workorder statuses: `open`, `in_progress`, `blocked`, `done`, `cancelled`
- Integer `priority`, free-form `tags`, and configurable list ordering
- Case-insensitive, relevance-ranked text search over titles, briefs, and
  descriptions using SQLite FTS5 BM25
- Typed `blocked_by`, `blocks`, and `relates` links between workorders
- `closed_at` timestamps and closed-date filtering
- Atomic batch creation and "complete with evidence" operations
- Reversible group and workorder archiving; no destructive deletes
- Compact list responses with separately retrievable long descriptions
- Append-only workorder history enforced by SQLite triggers
- Editable observations with optional cross-workorder links
- Project-local isolation; no global database
- SQLite WAL mode, foreign keys, schema versioning, and transactional numbering

## Installation

Using a virtual environment:

```bash
git clone https://github.com/jlitewski/workorder-mcp.git
cd workorder-mcp
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

On Windows, activate with `.venv\Scripts\activate`.

After activation, run the server with:

```bash
workorder-mcp
```

You can also run the package directly:

```bash
python -m workorder_mcp
```

## Install once for all projects

For normal use, the server only needs to be installed once. Each OpenCode
workspace starts its own server process in that workspace, which gives each
project a separate database.

Option 1: install it on `PATH` and use the `workorder-mcp` command directly.

Option 2: install the built wheel into a stable per-user environment:

```bash
python -m venv ~/.local/share/workorder-mcp/venv
~/.local/share/workorder-mcp/venv/bin/python -m pip install \
  /path/to/workorder-mcp/dist/workorder_mcp-*.whl
mkdir -p ~/.local/bin
ln -sf ~/.local/share/workorder-mcp/venv/bin/workorder-mcp \
  ~/.local/bin/workorder-mcp
```

Then use `workorder-mcp` in OpenCode if `~/.local/bin` is on `PATH`; otherwise
use the absolute path to the executable. On Windows, use a normal per-user
virtual environment and add its `Scripts` directory to `PATH`.

### Build distributions

```bash
python -m build
```

This creates a wheel and source distribution under `dist/`.

## OpenCode configuration

Add the MCP server to the project or global OpenCode configuration. Leave the
working directory at its default so each workspace gets its own database.

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "workorder": {
        "type": "local",
        "command": ["workorder-mcp"]
      }
    }
  }
}
```

If `workorder-mcp` is not on `PATH`, replace the command with the absolute path
to the executable installed in your environment.

You can also add it with the OpenCode CLI:

```bash
opencode mcp add workorder --global -- "$(command -v workorder-mcp)"
```

Do not set `pool: true` for this server. A shared connection would prevent each
workspace from resolving its own project-local database. OpenCode starts local
MCP servers in the workspace directory by default, which is the intended
behavior. Do not set `cwd` to the server repository or another fixed directory.

## Database override

`WORKORDER_DB_PATH` overrides the automatically discovered location:

```bash
WORKORDER_DB_PATH=/path/to/workorders.sqlite workorder-mcp
```

The CLI also supports an explicit path:

```bash
workorder-mcp --db /path/to/workorders.sqlite
```

## Tools

| Tool | Purpose |
| --- | --- |
| `createGroup` | Create a group and return its generated shorthand |
| `getGroupBrief` | Return only a group's brief |
| `getGroupDesc` | Return a group's long description, or `""` |
| `listGroups` | List compact group summaries, searchable and archive-aware |
| `updateGroup` | Correct a group's name, brief, or description |
| `archiveGroup` | Archive or restore a group and hide its workorders from default lists |
| `createWorkorder` | Create a workorder with a group-number ID |
| `createWorkorders` | Create a batch atomically, returning IDs in input order |
| `getWorkorder` | Return full workorder details, including links and tags |
| `listWorkorders` | List compact summaries with filters, relevance-ranked search, tags, and sorting |
| `updateWorkorder` | Update fields, priority, tags, and links; append history |
| `completeWorkorder` | Set `done` and optionally record evidence in one transaction |
| `archiveWorkorder` | Archive or restore a workorder |
| `getWorkorderHistory` | Return immutable history, newest first |
| `addObservation` | Attach durable context to a workorder |
| `updateObservation` | Edit observation text or its related-workorder link |
| `listObservations` | List observations chronologically |

Mutation tools (`createWorkorder`, `createWorkorders`, `updateWorkorder`,
`completeWorkorder`, `updateGroup`, `archiveGroup`, `archiveWorkorder`) return
the compact summary shape. Descriptions are only returned by `getWorkorder` and
`getGroupDesc`, which keeps create/update payloads bounded even for 100 KB
descriptions.

### Batch creation

`createWorkorders` creates a whole import in one transaction:

```text
createWorkorders(
  group="A",
  items=[
    {"title": "Define the file-set contract", "brief": "...", "kind": "bug"},
    {"title": "Decouple the hook", "brief": "...", "kind": "bug"}
  ]
)
```

Either every item is created or none is. IDs are assigned contiguously in input
order, and a failed batch consumes no numbers. Duplicate entries are allowed;
they become separate workorders. A batch accepts at most 100 items.

### Priority, sorting, and filters

`priority` is an optional non-negative integer where lower values sort sooner.
`updateWorkorder` changes it; `clear_priority=true` removes it.

`listWorkorders` accepts `sort`:

| `sort` | Order |
| --- | --- |
| omitted | Relevance when `query` is set, otherwise `updated` |
| `relevance` | Best text match first; requires a query with a term of at least 3 characters |
| `updated` | Newest activity first (feed order) |
| `id` | Creation order (`A-1`, `A-2`, ...) |
| `priority` | Lower priority first, unprioritized last, then creation order |

With a query, the default is relevance, not activity order. Without a query, the
default is activity order, which is feed order rather than backlog order. Pass
`sort="updated"` to keep activity order with a query, or `sort="priority"` for a
planned queue.

Other filters are `group`, `status`, `kind`, `query`, `tags`,
`closed_after`, `closed_before`, and `include_archived`.

### Text search

`query` matches workorders whose `title`, `brief`, or `description` contain
every whitespace-separated term, in any position. Terms are case-insensitive
literal substrings, so identifiers such as `A-1` or `magnetometer-hall` match,
punctuation at a term's edges is ignored, and FTS5 query syntax such as `OR`
or `*` is matched literally rather than interpreted. Terms of at least three
characters drive BM25 ranking, weighted title above brief above description;
shorter terms only filter. When `query` is present and `sort` is omitted,
results are ranked by relevance; queries with no term of at least three
characters fall back to activity order. `listGroups` still performs a plain
substring match over group name, brief, and description. Observations are not
searched. Empty queries are ignored.

### Dependencies and blockers

Workorders can declare typed links:

```text
createWorkorder(
  group="A",
  title="Decouple the hook",
  brief="...",
  blocked_by=["A-1"],
  relates_to=["A-6"]
)
```

`blocked_by` targets must already exist. Creating or updating a `blocks` link
that would close a dependency cycle is rejected with the cycle path in the
error. `getWorkorder` returns `links.blocks`,
`links.blocked_by`, and `links.relates`, each with the linked workorder's current
status. `links.is_blocked` is true when the workorder's status is `blocked` or
when it has at least one blocker that is not `done` or `cancelled`; closed
workorders always report `false`. Archived workorders remain linked and still
count as blockers until their status is closed; unarchive them or close them to
clear the dependency. A workorder cannot be marked `done` while its status is
`blocked` or an open blocker remains. `relates` links are symmetric. On update,
`blocked_by` and
`relates_to` replace the existing set; pass `[]` to clear.

Batch items may link only to workorders that already exist, including earlier
items in the same batch. Forward references within one batch are rejected
because the later workorder has no ID yet.

### Completion and closed dates

`completeWorkorder` sets `done` and appends an observation atomically:

```text
completeWorkorder(
  workorder_id="A-5",
  observation="Verified against clang-format 23.1.5."
)
```

The observation is optional. A direct `updateWorkorder(status="done")` is still
allowed for workorders that need no note, but both paths reject a `done`
transition while the workorder's status is `blocked` or an open blocker remains.
Move it to `open`/`in_progress`, and complete or remove the blocker, first.
Removing the last blocker and setting `done` in the same update is allowed, but
a separate move out of `blocked` is required. Completing an already-done or
cancelled workorder is rejected. Creating a workorder directly as `done` with an
open blocker is also rejected.

`closed_at` is set when a workorder becomes `done` or `cancelled`, and cleared
when it is reopened. `listWorkorders` accepts inclusive `closed_after` and
`closed_before` ISO 8601 bounds.

### Archiving

`archiveWorkorder` and `archiveGroup` set an `archived_at` timestamp. Archived
items keep their IDs, history, observations, and links. They are excluded from
default `listGroups` and `listWorkorders` results but remain retrievable by ID.
Pass `archived=false` to restore, or `include_archived=true` to list them. The
server never hard-deletes groups or workorders.

Workorder results explain *why* a row is hidden:

- `archived_at` is the effective archive timestamp (own or group).
- `archived_by` is `"workorder"` or `"group"`.
- `group_archived_at` is the containing group's archive timestamp, if any.

A workorder archived directly reports `archived_by="workorder"` even when its
group is also archived; `group_archived_at` still exposes the group state.

Archiving freezes content. Archived groups and workorders are read-only:
`createWorkorder`, `createWorkorders`, `updateWorkorder`, `completeWorkorder`,
`updateGroup`, `addObservation`, and `updateObservation` reject writes with an
error naming the restore operation. Restore the group first with
`archiveGroup(..., archived=false)`, then edit its workorders. Archive-state
changes remain available, so a group can always be restored.

### Tags

`tags` are optional cross-cutting labels such as `docs`, `hook`, or `ctest`.
Tags are trimmed, case-folded, deduplicated, and sorted. Control characters are
rejected. `listWorkorders` with `tags=["docs", "hook"]` matches workorders
carrying every listed tag. On update, `tags` replaces the existing set; pass
`[]` to clear.

### Upgrading

Schema changes run automatically on startup and preserve existing data. A
version 1 database migrates in place to the current schema; the `.agents`
directory is also given a `.gitignore` containing `*` if one does not exist.
Back up the database before upgrading a shared project.

Version 0.2.0 changes mutation responses to compact summaries. Call
`getWorkorder` or `getGroupDesc` when long text is needed, and expect the new
`priority`, `tags`, `links`, `closed_at`, and `archived_at` fields in results.
Version 0.2.1 adds archive provenance (`archived_by`, `group_archived_at`) and
makes `blocked` status and open blockers prevent completion.
Version 0.3.0 adds FTS5 relevance ranking. `listWorkorders` now orders results
by relevance when `query` is set and `sort` is omitted; pass `sort="updated"`
to keep activity order. Schema version 7 builds the search index automatically
for existing workorders. SQLite must be built with FTS5 and the trigram
tokenizer.
Version 0.3.1 changes multi-word queries from a contiguous phrase match to an
every-term match, so the words no longer need to be adjacent. Each term is a
literal substring; query syntax such as `OR` or `*` is not interpreted.

### Group shorthands

Shorthands use bijective base-26 numbering:

```text
A ... Z, AA ... AZ, BA ... ZZ, AAA ...
```

Group names are case-insensitive. Existing shorthands are reserved as group
names, and a generated shorthand skips names already used by other groups. A
group may share its own shorthand.

### Workorder IDs

Workorders use a stable, immutable public ID composed of the group shorthand and
a per-group sequence:

```text
A-1
A-2
B-1
```

### History

History is append-only and enforced with SQLite triggers. Updates record only
the fields that changed. Observation events record the observation ID and
changed field names without duplicating observation text. Values longer than
200 characters are stored as `{truncated, length, sha256}` fingerprints, so
history stays bounded and still proves that a field changed.

### Observations

Observations are editable but cannot be deleted. Each observation can
optionally link to a related workorder:

```text
addObservation(
  workorder_id="C-4",
  observation="A-1 implemented the shared parser API that this task should reuse.",
  related_workorder_id="A-1"
)
```

Set `clear_related_workorder=true` on `updateObservation` to remove an
existing link.

### Limits

| Field | Limit |
| --- | --- |
| Group name | 100 characters |
| Group brief | 500 characters |
| Group description | 100,000 characters |
| Workorder title | 200 characters |
| Workorder brief | 500 characters |
| Workorder description | 100,000 characters |
| Observation | 20,000 characters |
| Tag | 50 characters |
| Tags per workorder | 20 |
| Links per workorder | 100 |
| Batch size | 100 workorders |
| Page size | 100 items maximum |

Text fields reject NUL characters. IDs and pagination offsets are bounded to
safe SQLite ranges.

## Agent workflow

See [docs/agent-usage.md](docs/agent-usage.md) for a recommended workflow. A
project instruction template is available at
[docs/project-AGENTS.md](docs/project-AGENTS.md).

## Backup

The database is a normal SQLite file. Use SQLite's backup command while the
server is idle:

```bash
sqlite3 .agents/workorders.sqlite \
  ".backup '.agents/workorders-backup.sqlite'"
```

The `-wal` and `-shm` files are part of normal WAL operation and should not be
copied independently while the server is running.

## Development

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
pytest
ruff check .
ruff format --check .
```

On Windows, activate with `.venv\Scripts\activate`.

The test suite includes:

- Shorthand boundary and round-trip tests
- Project-root and database-isolation tests
- Schema, migration, and integrity tests
- Group, workorder, history, and observation behavior
- FTS5 ranking, migration, and trigger-synchronized index tests
- In-memory MCP tool tests
- Real stdio subprocess tests
- Concurrent group and workorder creation tests

## Requirements

- Python 3.11 or newer
- SQLite with `STRICT` table, JSON function, and FTS5 trigram tokenizer support

## License

MIT. See [LICENSE](LICENSE).
