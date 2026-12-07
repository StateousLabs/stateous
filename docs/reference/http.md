# The HTTP API

This page lists every route of the control plane's HTTP API, its body and its answer, and every refusal code.

The `token` commands and the `Client` use this API. A supervisor uses the `/tasks` routes.

## For every route

- The API has no prefix. For example, the health route is `GET /health`.
- A body is a JSON object. An empty body is the same as `{}`. A body can be at most 1 MiB, and it can nest at most 64 levels.
- An answer is JSON, except a `204` answer, which has no body.
- `stateous serve` has no authentication. A caller that reaches its port can call every route. In your own service, `create_app(plane, caller=fn)` gives each call a caller, and your authorizer decides. See [Tenancy](../concepts/tenancy.md).
- `create_app(plane, routes="tasks")` serves only `POST /tasks/claim`, `POST /tasks/heartbeat`, the report, note and memory routes, and `GET /health`. Every other route answers 404 `not_found`. See [Holders](../concepts/holders.md).
- A time is ISO 8601, in UTC, with `Z`, for example `2026-10-07T05:43:39Z`.

In the paths, `{id}` is a token's id or a task's id. A task's id is a whole number. Under `/holders` it is a holder, and under `/locks` a lock's name.

## The token

Many routes answer with a token, in this form:

```json
{
  "token": "TICKET-1",
  "state": "coding",
  "status": "active",
  "visit": 1,
  "context": {"repo": "acme/api"},
  "entered_at": "2026-10-07T05:43:39Z",
  "parent": "PLAN-1",
  "holder": "box-1",
  "locks": []
}
```

| Field | Meaning |
|---|---|
| `token` | The token's id. |
| `state` | The token's state. `__start__` is START and `__end__` is END. A token that ended keeps its last state. |
| `status` | `active`, `paused`, `completed`, `failed` or `cancelled`. |
| `visit` | How many times the token entered this state: 1 on the first visit. |
| `context` | The token's context. |
| `entered_at` | When the token entered this state. |
| `parent` | Only on a child token: the token whose parallel state started it. |
| `holder` | Who holds the token's task now, while it is claimed, waiting or reserved. `null` at other times. See [Holders](../concepts/holders.md). |
| `locks` | The locks that the token holds or waits for, as `{name, key, position}`. Position 0 means that it holds the lock; 1 is first in line. `[]` for none. See [Locks](../concepts/locks.md). |

## Tokens

### `POST /tokens`

Start a token.

| Body field | Meaning |
|---|---|
| `token` | The token's id: a letter or a digit, then up to 127 letters, digits, `.`, `_` or `-`. Optional: with no `token`, the control plane makes an id, a ULID of 26 characters. |
| `context` | The token's context, as a JSON object. The default is `{}`. |
| `labels` | The token's labels: an object of at most 16 string pairs, for example `{"user": "u42"}`. Optional. A key is a lower-case letter, then up to 63 lower-case letters, digits, `_`, `.` or `-`. A value has 1 to 256 characters. |

The answer is the token, with `201`. If the token exists, the answer is that token, unchanged, with `200`. Its first labels stay. With no `token`, the header `Idempotency-Key` makes the start safe to retry: the same key gives the same token, with `200`. A token with labels has the field `labels`, and a child token has its parent's labels.

### `GET /tokens`

List the tokens, the most recently moved first. The answer is a list of tokens.

| Query | Meaning |
|---|---|
| `status` | Only the tokens with this status. |
| `parent` | Only the children of this token, for example `GET /tokens?parent=<id>`. |
| `limit` | The most tokens in the answer: 1 to 1000. The default is 100. |
| `label` | Only the tokens with this label, as `key=value`. Give it once for each label, for example `?label=user=u42&label=project=p7`. |

### `GET /tokens/{id}`

One token. The answer is the token.

### `GET /tokens/{id}/history`

The token's history, in order. The answer is a list of entries:

```json
[{"seq": 6, "at": "2026-10-07T05:43:47Z", "kind": "event_accepted", "data": {"event": "done", "payload": null, "state": "coding"}}]
```

`seq` is the entry's number in the ledger. `kind` tells what happened, for example `entered`, `task_claimed` or `timer_fired`. `data` holds the facts of that kind. [The data](../inside/data.md) shows the entries of one token.

### `POST /tokens/{id}/events/{event}`

Fire an event on a token.

| Part | Meaning |
|---|---|
| Body field `payload` | The event's payload, as a JSON object. Optional. |
| Header `Idempotency-Key` | An idempotency key, from 1 to 256 characters, with no control characters. Optional. |

The answer is the token after the event. A second delivery with the same key changes nothing. Its answer is `{"duplicate": true, "token": {...}}`, with the token as it is now.

You cannot fire `timeout`, `error` or `joined`: the control plane fires them.

### `POST /tokens/{id}/pause`

Pause an active token. The answer is the token.

### `POST /tokens/{id}/resume`

Resume a paused token. The held events apply in order. The answer is the token.

### `POST /tokens/{id}/cancel`

Cancel an active or a paused token. The answer is the token.

The three steering routes take no body. A child token refuses them with `child_token`: steer its top token.

### `POST /tokens/{id}/purge`

Delete a token that ended, and each of its child tokens, for good: their rows in every table, in one transaction. The route takes no body. The answer is `200`:

```json
{"token": "TICKET-1", "purged": 3}
```

`purged` is how many tokens were deleted: the token and its children. It is `0` when there is no such token, for example after an earlier purge, so a purge is safe to send again. An active or a paused token refuses it with `token_live` (409): cancel it first. A child token refuses it with `child_token` (409): purge its top token. See [Purge](../concepts/pause-resume-cancel.md#purge).

### `POST /tokens/{id}/counts/reset`

Start the count of events again, so `count('x')` in a guard counts only the events `x` accepted after the call. The body is `{"events": ["review_failed", ...]}`: a list of 1 to 64 different names. A name is an event of the token's workflow, or one of Stateous's own events. The internal start marker cannot be reset. A workflow event named `started` can. The answer is the token.

The header `Idempotency-Key` is optional, and it follows the rules of firing an event. A second call with the same key changes nothing, and answers the token. The route works on an active or a paused token, at once, and on a child token. It moves nothing and changes no timer or task. The history records `counts_reset` with `events`. The authorizer checks `reset_counts` with the token's labels and, in the target, the event names.

A body is refused with `invalid_argument` (422), and nothing changes, when its list is empty or over 64 names. A repeated name, an unknown name, or an `events` that is not a list is refused the same way. An ended token is refused with `token_not_active` (409). See [Start a count again](../concepts/guards.md#start-a-count-again).

### `POST /tokens/{id}/release`

Release the holder of the token's task: fire `holder_lost` with `reason: "released"`. The body is `{"at": time|null}`. With no `at`, or `null`, it fires now. With `at`, a timer fires it then; a second call replaces the timer. The answer is the token.

`at` is ISO 8601 with a zone, such as `2026-12-07T09:00:00Z`. A time with no zone, or one that is not a time, is refused with `invalid_argument` (422), and nothing changes. A time in the past fires at the next tick.

The route refuses in three cases, all 409. A token that is not active gets `token_not_active`. A token with no task that has a holder gets `no_holder`. A state with no transition on `holder_lost` gets `no_holder_lost`. The authorizer checks `release` with the token's labels and a target: the token, its state and the holder of its task.

### `DELETE /tokens/{id}/release`

Remove the token's pending release. The answer is the token. With none pending it changes nothing and records nothing. It has the same refusals as the `POST`.

## The workflow

### `GET /workflow`

The graph file, as JSON. `stateous init supervisor` and `stateous token show --graph` use it. [The files](files.md) tells what the graph file holds.

### `GET /health`

The workflow's name and the graph's checksum:

```json
{"workflow": "sdlc", "checksum": "sha256:ce35bf07..."}
```

## Tasks

A supervisor uses these routes. A person or a program can also report the outcome of a waiting task.

### `POST /tasks/claim`

Take a task of the states that the supervisor serves: first one reserved for the claim's holder, then the oldest queued one. A task reserved for another holder is never taken.

With `capacity` on the control plane, a task that a limit holds back is skipped. If no task can be taken, the answer is 204 as for an empty queue. A limit that is malformed, or that disagrees with another of the same key, is 422 `invalid_argument`. See [Tenancy](../concepts/tenancy.md#capacity).

| Body field | Meaning |
|---|---|
| `supervisor` | The supervisor's name: 1 to 256 characters. Required. |
| `states` | The states that the supervisor serves: at most 1000 names. A state of a child workflow is `<workflow>/<state>`. A collector task is `@event:<name>`, or `<workflow>/@event:<name>`. Required. |
| `request` | A request id: 1 to 64 letters, digits, `.`, `_` or `-`. Optional. |
| `wait` | Seconds to wait for a task when none is queued: 0 to 30. Optional; the default is 0. |
| `labels` | Only a task whose token has each of these labels, for example `{"user": "u42"}`. Optional. |

With `wait`, the control plane holds the request until a task of the states is ready, or until the time ends. A client that goes away during the wait ends it. A task that the claim got just before the client went away stays claimed until its lease ends.

If no task is queued, the answer is `204`. Else the answer is the grant:

```json
{
  "task": 2,
  "token": "TICKET-1",
  "state": "testing",
  "visit": 1,
  "attempt": 1,
  "context": {"repo": "acme/api"},
  "memory": {},
  "entered_by": {"name": "done"},
  "reserved": false
}
```

A collector task has `"kind": "collect"`, the collected `"event"` and its `"payload"`. Its `state` is the claim name `@event:<name>`, and its `memory` is `{}`. A state task's answer leaves `kind`, `event` and `payload` out; a client reads a missing `kind` as `state`. See [The event collector](../concepts/collector.md).

`reserved` is `true` when the task was reserved for the claim's holder before the claim (`same_holder_of`). It is always in the answer. A client that reads a grant without it takes `false`.

`entered_by` is the name of the event that moved the token into the state. For the first state of a token, it is `__started__`. It has no payload: an event whose payload the token keeps declares `into=`, and the payload is in `context`.

The control plane keeps the last request id of each supervisor, and the task that it got. A claim with the same id gets the same task again, if the supervisor still holds it. Else the claim takes a new task. So a lost answer loses no task.

### `POST /tasks/heartbeat`

Renew the leases of the supervisor's tasks, in one call.

| Body field | Meaning |
|---|---|
| `supervisor` | The supervisor's name. Required. |
| `tasks` | The ids of the tasks that run: at most 1000. Required. |

The answer is `{"lost": [...]}`: the tasks that the supervisor no longer holds. The supervisor stops their routines.

### `POST /tasks/{id}/report`

The outcome of a task.

| Body field | Meaning |
|---|---|
| `kind` | `event`, `waiting`, `failed` or `done`. Required. `done` is for a collector task only: its handler returned. On a collector task, `event` and `waiting` are a failed attempt. `done` on a state task is `invalid_argument`. |
| `event` | The event's name, when `kind` is `event`. |
| `payload` | The event's payload, as a JSON object. Optional. |
| `error` | Why the task failed, when `kind` is `failed`. |
| `context` | The routine's writes to the context, as a JSON object. Optional. |
| `schedules` | The timers that the routine set: a list of `{"event", "payload", "after"}`. `after` is a duration, for example `"10m"`. Optional. |
| `attempt` | The attempt that the report is for. Optional. |
| `supervisor` | The name of the supervisor that holds the task. Required. A missing or null name is `invalid_body` (422). A task that another supervisor holds is `task_not_held` (409). |

The answer is the token after the outcome. An event that the state does not allow is refused with `event_not_allowed`.

### `POST /tasks/{id}/note`

One line of progress in the token's history.

| Body field | Meaning |
|---|---|
| `text` | The note: 1 to 500 characters, after the spaces at its two ends are removed. Required. |
| `supervisor` | The name of the supervisor that holds the task. Required. A missing or null name is `invalid_body` (422). |
| `attempt` | The attempt that the note is for. Optional. |

The answer is `204`.

### `PUT /tasks/{id}/memory`

Save one key of the routine's memory, at once.

| Body field | Meaning |
|---|---|
| `key` | The key: 1 to 128 characters. Required. |
| `value` | The value, as JSON. `null` deletes the key. Required. |
| `supervisor` | The name of the supervisor that holds the task. Required. A missing or null name is `invalid_body` (422). |
| `attempt` | The attempt that the write is for. Optional. |

The answer is `204`.

### The attempt

`attempt` is optional in a report, a note and a memory write. It names the attempt of the task that the request is for. The control plane refuses the request when the task is on a different attempt. The code is `attempt_over` when the task moved to a new attempt.

So a late report of an old attempt cannot land on a new attempt. The supervisor always sends the attempt of its grant. A request without `attempt` is for the current attempt.

## Holders

### `GET /holders/{id}`

What the control plane knows of a holder: the supervisor name, or what `holder_of` gave. A name with a space or `/` is sent percent-encoded.

The answer:

```json
{
  "holder": "my laptop",
  "last_contact": "2026-10-06T09:00:00Z",
  "quiet": false,
  "tasks": [{"task": 2, "token": "TICKET-1", "state": "coding", "status": "claimed", "attempt": 1}]
}
```

| Field | Meaning |
|---|---|
| `last_contact` | The holder's last claim, heartbeat, report, note or memory call, over all scopes. `null` if there was none. |
| `quiet` | `true` when a listed task is past its state's `quiet_after`, or the plane's. |
| `tasks` | The tasks that the holder has: `status` is `claimed`, `waiting` or `reserved`. A scoped caller sees the tasks of its scope. |

An unknown holder answers `last_contact` `null`, `quiet` `false` and no tasks. The authorizer checks `read`; a refusal is `forbidden` (403). The route is not in `routes="tasks"`.

### `POST /holders/{id}/release-all`

Release a holder from each active or paused token whose task it has: fire `holder_lost` with `reason: "revoked"`. The body is `{"labels": {...}}`; `labels` is optional and limits the tokens. The holder id is 1 to 256 characters, else `invalid_argument` (422). The answer:

```json
{"released": ["TICKET-1"], "skipped": ["TICKET-2"], "refused": []}
```

| Field | Meaning |
|---|---|
| `released` | Token ids that `holder_lost` was fired at. At a paused token, it is held until resume. |
| `skipped` | Token ids whose state has no transition on `holder_lost`. |
| `refused` | Token ids that the authorizer refused `release`. |

The authorizer is asked first, once, for the holder as a whole, with no token. A refusal is `forbidden` (403), and nothing is written. Then it is asked for each token.

The call also records that the holder was released for those labels. See [Release a holder](../concepts/holders.md#release-a-holder). The route is not in `routes="tasks"`.

## Locks

### `GET /locks/{id}`

Who holds one key of a lock now, and who waits for it. Here `{id}` is the lock's name, as `flow.lock` declares it. The query `?key=...` gives the rendered key, and it is required. The answer:

```json
{"name": "sprint_branch", "key": "s1:acme/api", "holder_token": "TICKET-1", "queue": ["TICKET-2"]}
```

| Field | Meaning |
|---|---|
| `holder_token` | The token that holds the lock. `null` when nobody holds it. |
| `queue` | The tokens that wait for it, the first in line first. |

The lock is the one of the caller's scope. An unknown lock name, or no `key`, is `invalid_argument` (422). The authorizer checks `read`; a refusal is `forbidden` (403). The route is not in `routes="tasks"`. See [Locks](../concepts/locks.md).

## Refusals

A refusal has a sentence and a code:

```json
{"error": "task 7 is at attempt 2, not attempt 1", "code": "attempt_over"}
```

The sentence is for people, and it can change. The code does not change: a program reads the code, never the sentence.

| Code | Status | Meaning |
|---|---|---|
| `token_not_found` | 404 | No token has this id. |
| `task_not_found` | 404 | No task has this id. |
| `not_found` | 404 | The API has no such path. |
| `method_not_allowed` | 405 | The path does not take this method. |
| `bad_request` | 400, or the status of the problem (413 for a body larger than 1 MiB) | The request cannot be read: bad JSON, a bad header. |
| `invalid_argument` | 422 | A supervisor name, a request id, a status, a limit or an attempt is out of range. Also a holder id, a lock name or key, a release time, a list of events to reset, a label set, or a capacity limit that is not valid. |
| `invalid_context` | 422 | A context or a context change does not agree with its model. Or a lock key cannot be rendered, is longer than 256 characters, or changed while the lock is held. |
| `invalid_payload` | 422 | A payload, a schedule, a note, a memory write or an idempotency key is not valid. |
| `invalid_token_id` | 422 | A token id breaks the pattern, or differs only in case from an existing one. |
| `invalid_body` | 422 | The body does not have the shape of the request. |
| `event_not_allowed` | 409 | The event cannot move the token in its state. |
| `token_not_active` | 409 | The token's status does not allow the request. |
| `no_holder` | 409 | The token is active but has no task with a holder, so there is no one to release. |
| `no_holder_lost` | 409 | The token's state has no transition on `holder_lost`, so a release would not move it. |
| `token_live` | 409 | The token, or a child of it, is active or paused, so it cannot be purged. Cancel it first. |
| `forbidden` | 403 | The control plane's authorizer refused the caller this action. |
| `child_token` | 409 | The token is a child of a parallel state; steer or purge its top token. |
| `task_not_held` | 409 | The task is not this supervisor's, or no one works on it now. |
| `attempt_over` | 409 | The request is for an attempt of the task that is over: the task moved to a new attempt. |
| `database_busy` | 503 | The database cannot take the request now; try again. |
| `not_serving` | 503 | This control plane no longer holds the database: another one took it. Stop this server. |
| `unexpected` | 500 | The request failed for a reason that no code above names. |

Trying again after `not_serving` does not help on this server. A supervisor still tries again, because another control plane can take over at the same URL. Its log line gives this code.

## See also

- [The commands](cli.md): the `token` commands, which send these requests.
- [Steer tokens](../how-to/steer-tokens.md): the `Client`, and its errors.
- [The internal workflows](../inside/workflows.md): what the control plane does for each request.
- [Reliability](../concepts/reliability.md): idempotency keys, leases and attempts.
