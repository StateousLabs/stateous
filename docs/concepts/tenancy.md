# Tenancy

## In one sentence

Labels scope tokens and tasks to your tenants, and your own authorizer decides who may do what with them.

## Why it exists

Stateous does not know what a user, a tenant or a plan is. Your product knows. One product keeps every tenant in one workflow. Another product runs a control plane for each tenant.

So Stateous gives two small tools, and no tenancy model. Your code decides how to use them.

## How it works

**Labels.** A token gets labels at start, and a routine reads them as `ctx.labels`, for example `{"user": "u42", "project": "p7"}`.

- A token has at most 16 labels. A key is a lower-case letter, then up to 63 lower-case letters, digits, `_`, `.` or `-`. A value is a string of 1 to 256 characters.
- Labels never change after the start. A child token of a parallel state gets its parent's labels.
- A claim with labels takes only a task whose token has each of them. A claim with no labels takes any task.
- A list of tokens can filter by labels. Notices and "task ready" carry the labels.

**The authorizer.** `ControlPlane(..., authorize=fn)` calls `fn(caller, action, labels)` for each call, or `fn(caller, action, labels, target)` (see the target below). It returns True to allow. A refusal raises `Forbidden`, with the code `forbidden`; over HTTP it is 403.

| Action | Labels that it gets |
|---|---|
| `start` | The labels that the start gives. |
| `claim` | The labels that the claim asks for, `{}` for none. |
| `report`, `note`, `memory`, `heartbeat` | The labels of the task's token. A refused heartbeat task counts as lost. |
| `fire`, `pause`, `resume`, `cancel`, `read` | The labels of the token. A list keeps only the tokens that the caller may read. |
| `reset_counts` | The labels of the token. A refusal changes nothing. |
| `release` | The labels of the token. `release_all` asks once first, with the given labels and `Target(holder=...)` and no token. A refusal is `Forbidden`, and nothing is written. Then it asks for each token, and lists a refused token in `refused`. |
| `read` of a holder | The labels of the call's scope, or `{}` with no scope or under `ALL_SCOPES`. A refusal is `Forbidden`; over HTTP, 403. |
| `purge` | The labels of the token, read under its lock in the transaction of the purge. The authorizer runs while the purge holds the lock of the token's family. So it must not call the same control plane for that token: the call would wait for that lock until `lock_timeout`. A purge of a token that is not there in the call's scope is not checked: it deletes nothing. |

An authorizer that allows each action that it does not name also allows `purge`, which came in 0.6.0. Name `purge` in your authorizer.

**The target.** An authorizer may take a fourth parameter: `fn(caller, action, labels, target)`. `target` is a frozen `Target`, exported from `stateous`. A function with three parameters works as before. The control plane counts the parameters once, when it is made. Any other number raises `TypeError`.

| Field | What it holds |
|---|---|
| `token` | The token that the call acts on, or whose task it acts on. None for `claim`. For `start`, the id that the caller gave, else None. |
| `state` | The token's state. For a task action, the task's state; for a collector task, `@event:<name>`. None for `start`, `purge` and a list read. |
| `holder` | For a task action, the holder of the task acted on, a collector task included. Otherwise the holder of the token's current task (claimed, waiting or reserved). None when no one holds it. |
| `caller_holder` | `holder_of(caller, supervisor)`, for `claim`, `heartbeat`, `report`, `note` and `memory`. None otherwise. |
| `states` | `claim`: the states and `@event:` names that it asks for. Empty otherwise. |
| `event` | `fire`: the event's name. None otherwise. |
| `events` | `reset_counts`: the event names. Empty otherwise. |

A `claim` is checked once, before any task is chosen. An allowed claim still takes only tasks that match its states and labels. A `read` of a holder or a lock has an empty target. A `purge` reads its target under the family's lock, like its labels.

```python
def device_of(caller, supervisor):
    """The caller is the device; the service itself (None) uses the supervisor name."""
    return supervisor if caller is None else caller


def own_device(caller, action, labels, target):
    """A release is allowed only for the device that holds the task."""
    return action != "release" or caller == target.holder


plane = ControlPlane(graph, database=url, authorize=own_device, holder_of=device_of)
```

**Ids for each scope.** `ControlPlane(..., scope=["user"])` names the labels of a scope, at most 4. A token id is then unique only within those labels' values: user u1 and user u2 can both have `T-1`.

- A call names its scope with `scope=`, or your function `scope_of(caller)` gives it.
- A call never reaches another scope: such a token or task is not found (404). A list and a claim stay in the scope.
- A start takes its scope from its labels. A start whose labels name another scope than the caller's is `Forbidden`.
- `ALL_SCOPES` lets a trusted caller act across scopes, for example an admin view. An id that is in several scopes then needs `scope=`.
- The namespace keeps its scope. Another scope is refused with `ScopeConflict` while the namespace has any token.
- Inside, Stateous keeps a key made of a hash of the scope and the id. Every id that you see is the plain id.

**Ids that Stateous makes.** A start with no id gets a ULID: 26 characters, and ids made later sort later. With `key=`, an idempotency key, a retry in the same scope gets the same token.

**The caller.** Stateous never makes a caller. Each transport passes one through:

- HTTP: `create_app(plane, caller=fn)`, where `fn(request)` reads, for example, a user id that your gateway checked.
- In process: `InProcess(plane, caller=...)`.
- Your queue: `answer(plane, call, caller=...)`.
- Your own code: the keyword `caller` of each `ControlPlane` method.

**Entitlements.** `plane.count_claimed(labels)` counts the tasks claimed now for those labels. Your authorizer can use it, for example to allow about 3 tasks at a time on a plan. `plane.count_holder(holder, labels)` counts the tasks of one holder in the same way. It is a soft limit: two claims at the same moment can both see 2, and both claim. For a limit that is never exceeded, use capacity.

## Capacity

**Hard capacity.** `ControlPlane(..., capacity=fn)` calls `fn(caller, labels)` for each claim. It returns a list of `Limit`, exported from `stateous`. The claim takes a task only if every limit that matches it stays at or below its `max`. Two claims at the same moment never exceed `max`, on one plane or on replicas over one database.

| Field | What it means |
|---|---|
| `key` | 1 to 256 characters. Limits with the same key share one count, for example `"sub:ACME"`. |
| `max` | The most tasks counted at once. An integer, 0 or more. |
| `labels` | Count only tasks whose token has these labels. Default `{}`. |
| `states` | Count only these claim names: a state, `<workflow>/<state>` or `@event:<name>`. Default None: all. |
| `per_holder` | Count only the tasks of the claim's holder. Default False. |
| `counting` | `claimed` counts claimed tasks. `held` counts claimed, waiting and reserved tasks. Default `claimed`. |

- Limits that share a key must have the same `labels`, `states`, `per_holder` and `counting`. Else the claim fails with `invalid_argument` (422), and changes nothing.
- A task that already counts is never held back by that limit, and adds 0. For example, a task reserved for this holder under `held`. This holds even when reservations pushed the count over `max`. A task that waits for a lock adds 0.
- A key must mean the same limit in every claim's `capacity` function. Else the lock names differ, the counts overlap, and claims can race past `max`.
- When a limit holds back every task, the claim answers as if nothing were queued: 204, or it keeps waiting with `wait`. History records nothing. A claim tries the next task in claim order.
- A count never spans planes. It is kept for each plane namespace.
- `count_claimed` stays a soft count, for reads.

```python
def capacity(caller, labels):
    """At most 3 tasks at once for a subscription."""
    return [Limit(f"sub:{labels['tenant']}", 3, labels={"tenant": labels["tenant"]})]


plane = ControlPlane(graph, database=url, capacity=capacity)
```

## Example

Each user may act only on the tokens of that user. The service itself calls with no caller:

```python
from collections.abc import Mapping

from stateous.control.access import Action


def only_own(caller: object, action: Action, labels: Mapping[str, str]) -> bool:
    """A user may act only on the tokens with the label `user` of that user."""
    return caller is None or labels.get("user") == caller
```

A supervisor of user `u42` then claims with `labels={"user": "u42"}`, and its requests carry `u42` as the caller.

## Guarantees

- A refused call changes nothing.
- A claim with labels never takes a task of a token without those labels.
- A waiting claim with labels is not woken by a task of other labels.

## See also

- [Run replicas](../how-to/run-replicas.md): several control planes of one workflow.
- [Transports](transports.md): how the caller reaches the control plane.
- [Embed a control plane](../how-to/embed-a-control-plane.md): `ControlPlane` in your service.
- [The Python API](../reference/python.md): `Forbidden`, `Action` and `Authorize`.
- [Example: deploys](../examples/deploys.md): at most two deploys at once for an organisation.
- [Example: render-farm](../examples/render-farm.md): a scope for each team, and an authorizer that reads the target's holder, so only a machine's owner may release it.
- [Example: expense-approval](../examples/expense-approval.md): an authorizer that reads `target.event`, so only finance may fire `paid`.
