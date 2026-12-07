# Locks

## In one sentence

A lock lets one token at a time work in the states that hold it, for each key, while the other tokens wait in order.

## Why it exists

Some work must not overlap. Two merges into one branch break each other. Two deploys to one place race.

You could add a waiting state and a guard by hand. Then every token polls, and the order is luck. A lock keeps the wait inside the state, in first-come order.

## How it works

**Declare it.** `flow.lock(name, key)` names the lock and its key's template. A state takes it with `holds=`:

```python
lane = flow.lock("sprint_branch", key="{labels.sprint}:{ctx.repo}")
merging = flow.state("merging", holds=lane)
ci = flow.state("ci", holds=lane)
conflict = flow.state("conflict", holds=lane)
```

- The name is like a state name. One lock name has one key across the graph file, child workflows included.
- The key is literal text with `{labels.<key>}` and `{ctx.<field>}` parts. Each token renders it when it enters a holding state.
- Compile checks that each `ctx` field is a string field of the context model. Each label is written as a literal key.
- `holds=` goes on any state with a routine, waiting states included. A parallel state has no task, so it holds no lock.
- A state holds at most one lock.
- The rendered key is 1 to 256 characters. A missing label, a missing field or a longer key refuses the entering event with `invalid_context`.
- Locks are kept for each scope: two scopes never share a lock.

**Acquire.** A token enters a state that holds the lock, for its key.

- If nobody holds the key and nobody waits for it, the token takes it at once. The history says `lock_acquired` with `lock` and `key`. Its task is queued as usual.
- Else the token still enters the state. Its task gets the status `lock_wait`, and the token joins the end of the queue. The history says `lock_waiting` with `lock`, `key` and `position`.
- Positions start at 1. A free lock that still has waiters goes to the first of them, never to a newcomer.

**Keep.** A move between two states that hold the same lock keeps it. The key is rendered again. A different key is refused with `invalid_context`: `lock 'L': the key changed from 'a' to 'b' while held`. The token does not move.

**Release.** A move to a state without the lock, an end, or a cancel releases it in the same transaction. The history says `lock_released` with `lock` and `key`. A paused token keeps its lock.

**Leave the queue.** A waiting token that leaves its state leaves the queue, and its `lock_wait` task is cancelled. If it enters another state that holds the same lock, it joins the queue again at the end, with a new `lock_waiting`.

**Grant.** The grant comes right after the release commits, before the releasing call returns. It runs in a transaction of its own.

- The first token in the queue gets the lock, with `lock_acquired`.
- Its `lock_wait` task becomes `queued`. With `same_holder_of`, it becomes `reserved` for that holder.
- A holder that `release_all` released gets no reservation. The task is cancelled at once, and the token gets `holder_lost`.
- A grant to a paused token queues the task. The task becomes claimable on resume.
- The clock grants a free lock that still has waiters, at each tick. So a crash between the release and the grant strands nobody.
- A grant that fails after the release is logged, not raised. The clock grants it later.

**A waiting task.** A `lock_wait` task has no holder. No supervisor can claim it. It counts for no holder, and it gives no presence. `release_holder` and `release_all` do not reach it. Timeouts count from entering the state, waiting included. A run limit counts from the claim, so waiting does not count.

**Read a lock.** `plane.lock(name, key)` returns a `LockState`: `name`, `key`, `holder_token` and `queue`. `holder_token` is `None` when nobody holds it. `queue` lists the waiting tokens, the first in line first. An unknown lock name is `invalid_argument`. Locks are kept for each scope, so `scope=ALL_SCOPES` is refused with `invalid_argument`. Over HTTP it is `GET /locks/{name}?key=...`, and `Client.lock(name, key)` calls it.

A token shows its locks in `locks`: a list of `{name, key, position}`. Position 0 means that it holds the lock.

## Example

Two tickets of sprint `s1` merge into `acme/api`. The workflow above gives them the key `s1:acme/api`.

1. `T-1` enters `merging`. Nobody holds the key, so `T-1` takes it: `lock_acquired`.
2. `T-2` enters `merging`. Its task is `lock_wait`, at position 1: `lock_waiting`.
3. `T-1` moves on to `ci`, which holds the same lock. It keeps the lock.
4. `T-1` leaves `ci` for a state without the lock: `lock_released`.
5. Before that call returns, `T-2` gets the lock: `lock_acquired`. Its task is queued, and a supervisor claims it.

After step 2, `plane.lock` shows the holder and the queue:

```python
state = plane.lock("sprint_branch", "s1:acme/api")
# LockState(name="sprint_branch", key="s1:acme/api", holder_token="T-1", queue=["T-2"])
```

## Guarantees

- One token at a time holds a lock key, also with replicas on one Postgres database.
- Waiters get the lock in the order they entered, first come first served.
- A free lock with waiters never goes to a newcomer.
- The grant comes before the releasing call returns. A grant that fails is made by the clock's next tick.
- A grant never fails the releasing call.
- A paused token keeps its lock.
- Not guaranteed: how long a token waits. A holder that never moves on keeps the lock.

## See also

- [Tasks and routines](tasks-and-routines.md): the status `lock_wait`.
- [Holders](holders.md): `same_holder_of` and released holders.
- [Timers and timeouts](timers.md): a timeout counts the wait.
- [The HTTP API](../reference/http.md): `GET /locks/{name}`.
- [Limits](../reference/limits.md): the lock key's length.
- [Example: deploys](../examples/deploys.md): a lock for each environment.
