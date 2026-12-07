# The data

This page describes the tables of the control plane's database, the supervisor's outbox, and the rows of one token after it completes.

The control plane keeps all of its data in one database, SQLite or Postgres. The supervisor keeps only its outbox, a SQLite file in its folder.

## The tables

The tables have no foreign keys. The diagram shows the logical links: a column that holds the id of a row in a different table.

```mermaid
erDiagram
    tokens ||--o{ ledger : "token, the history"
    tokens ||--o{ tasks : "token, a task for each visit"
    tokens ||--o{ timers : "token, timeouts and timers"
    tokens ||--o{ memory : "token, the memory of routines"
    tokens |o--o{ tokens : "parent, the child tokens"
    tasks |o--o| claims : "task_id, the last claim"
    tokens ||--o{ notices : "token, changes for your handler"
    tokens ||--o{ token_labels : "token, its labels as rows"
    tasks }o--o| holders : "holder, who holds the task"
    holders ||--o{ quiet_marks : "holder, tokens told it is quiet"
    tokens ||--o{ quiet_marks : "token"
    tokens ||--o| locks : "token, the lock it holds"
    tokens ||--o{ lock_queue : "token, the locks it waits for"
    holders ||--o{ released_holders : "holder, released by release_all"

    tokens {
        string token PK
        string state
        string status
        int visit
        json context
        datetime entered_at
        string parent
        string workflow
        json labels
    }
    token_labels {
        string token PK
        string key PK
        string value
    }
    ledger {
        string token PK
        int seq PK
        datetime at
        string kind
        string key
        json data
    }
    tasks {
        int id PK
        string token
        string state
        int visit
        string status
        int attempt
        string claimed_by
        datetime lease_until
        datetime queued_at
        string holder
        datetime claimed_at
        string reserved_for
        int failures
        string kind
        string event
        json payload
    }
    holders {
        string holder PK
        datetime last_contact
    }
    quiet_marks {
        string holder PK
        string token PK
        datetime since
    }
    locks {
        string scope PK
        string name PK
        string key PK
        string token
        datetime since
    }
    lock_queue {
        int id PK
        string scope
        string name
        string key
        string token
        datetime at
    }
    released_holders {
        int id PK
        string holder
        json labels
        datetime at
    }
    timers {
        int id PK
        string token
        string state
        int visit
        string event
        json payload
        datetime set_at
        datetime due_at
        string status
        string kind
    }
    memory {
        string token PK
        string state PK
        string key PK
        json value
    }
    claims {
        string supervisor PK
        string request
        int task_id
        int attempt
    }
    control_plane {
        int id PK
        string structure
        string checksum
        string serving
        datetime since
        json scope
        bool notices
    }
    notices {
        int id PK
        string family
        string token
        string parent
        string workflow
        string kind
        string event
        json payload
        string state
        datetime at
        json labels
    }
    replicas {
        string holder PK
        string structure
        string checksum
        string scope
        datetime seen
    }
    start_keys {
        string digest PK
        string key PK
        string token
    }
    stateous_version {
        string version_num PK
    }
```

| Table | What it holds | Which workflows write it |
|---|---|---|
| `ledger` | The history of each token. One row for each change, numbered by `seq` for each token. A row is never changed. Only a purge deletes it. `key` holds the idempotency key of an event from outside. | All workflows that change a token, and Reset counts. Purge. |
| `tokens` | Where each token is now: its state, its status, its visit of the state, and its context. A child token has `parent` and `workflow`. | Start a token, Fire an event, Report an outcome, Timer fires, Lease expiry, Pause and resume, Cancel, Join, Purge. |
| `tasks` | One row each time a token enters a state that is not parallel, and one for each collected event. `attempt` counts the claims. `lease_until` is set while a supervisor holds the task. An id is never given again, also on SQLite (`AUTOINCREMENT`), so a late report of a purged task cannot reach a new task. `holder` names who holds the task, and stays when the task is done. `claimed_at` is the start of the current claim. `reserved_for` names the only holder that may claim a reserved task. `failures` counts the failed attempts. `kind` is `state`, or `collect` for a task that collects an event, with its `event` and `payload`. | Start a token, Fire an event, Claim a task, Heartbeat, Report an outcome, Lease expiry, Timer fires, Collect an event, Cancel, Join, Purge. |
| `timers` | The timeout of a state (`kind` is `timeout`), the timers of routines (`kind` is `timer`), the run limit of a state (`run_limit`), and the planned release of a holder (`release`). | Start a token, Fire an event, Report an outcome, Lease expiry, Timer fires, Release a holder, Pause and resume, Cancel, Join, Purge. |
| `replicas` | One row for each control plane that serves the namespace as a replica (`exclusive=False`). Its clock renews `seen`; a row older than 30 seconds has lapsed. | Serve, and its clock. |
| `start_keys` | The idempotency key of a start with no id, in its scope, and the token that it made. A retry with the same key gets that token. | Start a token, Purge. |
| `token_labels` | One row for each label of a token, so a claim or a list can filter by labels. `tokens.labels` has the same labels. | Start a token, Join (a child copies its parent's labels), Purge. |
| `holders` | One row for each holder, for all scopes. `last_contact` is the last time its supervisor made contact. | Claim a task, Heartbeat, Report an outcome (also notes and memory writes). |
| `quiet_marks` | One row for each token that was told that its holder is quiet, in the current absence. It is deleted when the holder is back. | Holder goes quiet, Holder comes back, Purge. |
| `locks` | The token that holds each lock, by scope, name and key. | Take a lock, Grant a lock, Purge. |
| `lock_queue` | The tokens that wait for a lock, in the order of `id`. | Take a lock, Grant a lock, Purge. |
| `released_holders` | One row for each holder and set of labels that `release_all` released. The holder's next claim in that scope deletes it. | Release a holder, Claim a task. |
| `memory` | The routine's memory: one key and its value, for one token and one state. The rows of a token are deleted when it ends. | Report an outcome (memory writes), and the end of a token. Purge. |
| `claims` | The last claim of each supervisor: the request id, and the task and attempt that it got. An empty `task_id` means that the claim got no task. After a purge, `task_id` can name a task that is gone: a repeat of the claim finds no task, and is a new claim. | Claim a task. |
| `control_plane` | One row. The structure and the checksum of the graph on record, and the control plane that holds the database now. `notices` says if each change also writes a notice. | Serve, and its clock. |
| `notices` | Changes that your handler did not get yet: an accepted event, the end of a token, the last failure of a task. A row is deleted when the handler has it. `family` is the top token of the token's family. A purge deletes the rows of the family. The table stays empty while `notices` is off. | Fire an event, Report an outcome, Timer fires, Pause and resume, Cancel, Join, Purge. |
| `stateous_version` | The version of the schema of the tables. It has its own name, so a different application can use Alembic in the same database. | Serve, at start. |

On Postgres, the tables of one workflow are in its namespace, a schema. The default namespace is `stateous`.

Times are in UTC, without a time zone. `stateous token show` prints them in local time.

## The statuses

| Table | Column | Values |
|---|---|---|
| `tokens` | `status` | `active`, `paused`, `completed`, `failed`, `cancelled` |
| `tasks` | `status` | `queued`, `claimed`, `waiting`, `reserved`, `lock_wait`, `done`, `failed`, `cancelled` |
| `tasks` | `kind` | `state`, `collect` |
| `timers` | `status` | `pending`, `fired`, `cancelled` |
| `timers` | `kind` | `timeout`, `timer`, `run_limit`, `release` |

## The outbox

The outbox is the file `.stateous/outbox.db` in the supervisor's folder. It has one table, `messages`:

| Column | What it holds |
|---|---|
| `id` | The order of the messages. A later message has a higher id. |
| `task`, `attempt`, `token` | The task and the attempt of the grant that wrote the message. |
| `kind` | `report`, `note` or `memory`. |
| `body` | A report: the outcome (`kind`, `event`, `payload`, `error`, `context`, `schedules`). A note: `text`. A memory write: `key` and `value`. |
| `created_at` | When the supervisor wrote it. |

The supervisor writes each message to the outbox, and commits it, before it sends the message. It removes the message when the control plane accepts it or refuses it. After a task is lost, it removes the messages of that attempt. The outbox is empty when all messages went.

## How the data changes along the chain

The data of a token goes from one workflow to the next. This diagram shows where each field comes from, and where it goes:

```mermaid
flowchart LR
    startbody["POST /tokens<br/>token, context"] --> tokenrow["tokens<br/>context, state, visit"]
    tokenrow --> grant["grant<br/>context, memory, entered_by name"]
    memoryrow["memory<br/>key, value"] --> grant
    grant --> ctx["ctx in the routine<br/>ctx['key'], ctx.memory, ctx.entered_by"]
    ctx -->|"ctx['key'] = value"| outcome["report<br/>event, payload, context, schedules"]
    ctx -->|"ctx.memory[key] = value"| memoryrow
    outcome --> accepted["ledger event_accepted<br/>event, payload, state"]
    outcome -->|"context changes"| tokenrow
    outcome -->|"schedules"| timerrow["timers<br/>event, payload, due_at"]
    outcome -->|"payload, by into="| tokenrow
    accepted -->|"the event's name"| grant
    tokenrow -->|"a child's context"| branches["joined payload<br/>branches"]
    branches -->|"by into= of the parallel state"| tokenrow
```

- The context starts in `POST /tokens`. The control plane adds the defaults of the model, and keeps it in `tokens.context`.
- A grant copies the context and the memory of the state to the supervisor. The routine reads them as `ctx`.
- The routine's writes to `ctx` go back in the report. The control plane checks them against the model, and saves them with the move.
- The event and its payload of the move go to the ledger. The routine of the next state gets only the event's name, as `ctx.entered_by.name`.
- An event with `into="key"` also saves its payload in `tokens.context`, before the guards run.
- When a child token ends, its context goes into the `joined` payload of its parent. A parallel state with `into="key"` saves that payload in the parent's context.

## A worked example: one token of `orders`

These are the rows of the token `ORDER-1` of the `orders` workflow of [Getting started](../getting-started.md), after it completed. They come from a real run on SQLite: `stateous serve`, `stateous supervise`, then `stateous token start ORDER-1 '{"title": "first order"}'`. The host name of the computer is replaced with `build-box-1`.

### `ledger`

| token | seq | at | kind | key | data |
|---|---|---|---|---|---|
| ORDER-1 | 1 | 2026-10-16 20:48:44.845389 | started | | `{"context": {"title": "first order", "verdict": null}}` |
| ORDER-1 | 2 | 2026-10-16 20:48:44.845389 | event_accepted | | `{"event": "__started__", "payload": null, "state": "__start__"}` |
| ORDER-1 | 3 | 2026-10-16 20:48:44.845389 | entered | | `{"state": "draft", "visit": 1}` |
| ORDER-1 | 4 | 2026-10-16 20:48:44.845389 | task_queued | | `{"task": 1, "state": "draft"}` |
| ORDER-1 | 5 | 2026-10-16 20:48:45.546816 | task_claimed | | `{"task": 1, "supervisor": "build-box-1", "holder": "build-box-1", "attempt": 1, "reserved": false}` |
| ORDER-1 | 6 | 2026-10-16 20:48:45.575304 | event_accepted | | `{"event": "submitted", "payload": null, "state": "draft"}` |
| ORDER-1 | 7 | 2026-10-16 20:48:45.575304 | task_done | | `{"task": 1}` |
| ORDER-1 | 8 | 2026-10-16 20:48:45.575304 | entered | | `{"state": "review", "visit": 1}` |
| ORDER-1 | 9 | 2026-10-16 20:48:45.575304 | task_queued | | `{"task": 2, "state": "review"}` |
| ORDER-1 | 10 | 2026-10-16 20:48:45.592695 | task_claimed | | `{"task": 2, "supervisor": "build-box-1", "holder": "build-box-1", "attempt": 1, "reserved": false}` |
| ORDER-1 | 11 | 2026-10-16 20:48:45.609424 | context_changed | | `{"keys": ["verdict"]}` |
| ORDER-1 | 12 | 2026-10-16 20:48:45.609424 | event_accepted | | `{"event": "reviewed", "payload": {"approved": true, "note": ""}, "state": "review"}` |
| ORDER-1 | 13 | 2026-10-16 20:48:45.609424 | task_done | | `{"task": 2}` |
| ORDER-1 | 14 | 2026-10-16 20:48:45.609424 | completed | | `{}` |

Rows with the same `at` were written in one transaction. For example, rows 6 to 9 are the report of task 1: the event, the end of the task, and the entry into `review`.

### `tokens`

| token | state | status | visit | context | entered_at | parent | workflow |
|---|---|---|---|---|---|---|---|
| ORDER-1 | review | completed | 1 | `{"title": "first order", "verdict": {"approved": true, "note": ""}}` | 2026-10-16 20:48:45.575304 | | |

A completed token keeps the state that it came from. `END` is never a value of `state`.

### `tasks`

| id | token | state | visit | status | attempt | claimed_by | lease_until | queued_at |
|---|---|---|---|---|---|---|---|---|
| 1 | ORDER-1 | draft | 1 | done | 1 | build-box-1 | | 2026-10-16 20:48:44.845389 |
| 2 | ORDER-1 | review | 1 | done | 1 | build-box-1 | | 2026-10-16 20:48:45.575304 |

The lease is cleared when a task is done. The table also has the columns `holder`, `claimed_at`, `reserved_for`, `failures`, `kind`, `event` and `payload`, which the run did not print.

### `timers` and `memory`

Both tables are empty. The states of `orders` have no `timeout=`, and the routines set no timers. The routines wrote no memory. Also, the memory of a token is deleted when it ends.

### `claims`

| supervisor | request | task_id | attempt |
|---|---|---|---|
| build-box-1 | eebe09928fb149949cb05e9fcb8740ff | | |

The supervisor claims again each second when it gets no task. So its last claim got no task, and `task_id` is empty.

### `control_plane` and `stateous_version`

| id | structure | checksum | serving | since |
|---|---|---|---|---|
| 1 | sha256:77510d7465e1e6d8061c1018f6f152e6136aa15304b08e92be3efa62174d7851 | sha256:77510d7465e1e6d8061c1018f6f152e6136aa15304b08e92be3efa62174d7851 | build-box-1:17932:a160cedc | 2026-10-16 20:49:08.725674 |

| version_num |
|---|
| 0003 |

`structure` and `checksum` are equal here, because no state has `timeout=` or `retries=`. `serving` names the control plane as `host:pid:id`. The clock writes `since` again about each 10 seconds.

### The outbox

After the run, the table `messages` of `orders-supervisor/.stateous/outbox.db` is empty. Each report reached the control plane.

## See also

- [The internal workflows](workflows.md): the steps that write these rows.
- [Reliability](../concepts/reliability.md): the ledger, leases and the outbox.
- [The words inside](words.md): [ledger](words.md#ledger) and [outbox](words.md#outbox).
