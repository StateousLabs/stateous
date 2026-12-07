# The Python API

This page lists every public name of the `stateous` package and of `stateous.client`. The text comes from the docstrings in the code.

Import each name from `stateous`, for example `from stateous import Workflow`. Import the client's errors from `stateous.client`.

## Write a workflow

You write a workflow in `flow.py`, with `Workflow`, `START` and `END`. `stateous compile` reads it. See [Write a workflow](../how-to/write-a-workflow.md).

::: stateous.Workflow

::: stateous.START

::: stateous.END

A parallel state with `into=` keeps the data of its join in the context, as `Branches`. See [Parallel and nested work](../concepts/parallel.md).

::: stateous.Branches

::: stateous.Branch

## Write a routine

A routine is a function in the supervisor's folder. `@on_state` marks it, `@on_event` marks the collector of an event, `ctx` is its `Context`, and it returns an `Occurrence`. The generated `contract.py` gives the `StateRef` of each state. See [Write a routine](../how-to/write-a-routine.md).

::: stateous.on_state

::: stateous.on_event

::: stateous.Context
    options:
      merge_init_into_class: false
      show_attribute_values: false

::: stateous.StateRef

::: stateous.Occurrence

::: stateous.OutcomeError

To run a supervisor from your own program, over a transport that you choose, call `supervise`.

::: stateous.supervise

## Bring your own transport

Import these names from `stateous.transport`. See [Write a transport](../how-to/write-a-transport.md).

::: stateous.transport.Transport

::: stateous.transport.CallingTransport

::: stateous.transport.Call

::: stateous.transport.Reply

::: stateous.transport.Refused

::: stateous.transport.NotReached

The control plane's side answers each call with `answer`. Stateous's own transports are `InProcess` and `HttpTransport`.

::: stateous.control.answer.answer

::: stateous.control.inprocess.InProcess

::: stateous.supervisor.remote.HttpTransport

To prove a transport, run the test kit in a test.

::: stateous.testing.check_transport

## Talk to the control plane

A program outside uses `Client` to start, fire, read and steer tokens. Each method sends one request of [the HTTP API](http.md). See [Steer tokens](../how-to/steer-tokens.md).

::: stateous.Client

::: stateous.client.ClientError

::: stateous.client.NotFound

::: stateous.client.Refused

::: stateous.client.Unreachable

## Run a control plane in your service

`ControlPlane` is one workflow over one database, in your own process. `stateous serve` uses it too. See [Embed a control plane](../how-to/embed-a-control-plane.md).

::: stateous.ControlPlane

::: stateous.Token

::: stateous.HistoryEntry

::: stateous.Fired

::: stateous.Purged

`ControlPlane.holder` answers a `Holder`: the last contact of a holder, whether it is quiet, and its tasks. See [Holders](../concepts/holders.md#presence-is-the-holder-still-there).

::: stateous.Holder

::: stateous.TaskRef

`ControlPlane.reset_counts(token, events, key=None)` starts the count of each named event again, and `Client.reset_counts` does the same over HTTP. A reset moves nothing. See [Start a count again](../concepts/guards.md#start-a-count-again).

`ControlPlane.release_holder`, `cancel_release` and `release_all` release a holder from its tasks. `release_all` asks the authorizer once first, with `Target(holder=...)` and no token. A refusal raises `Forbidden` and writes nothing. It answers a `ReleaseAll`. See [Release a holder](../concepts/holders.md#release-a-holder).

::: stateous.ReleaseAll

`ControlPlane.lock` answers a `LockState`: who holds one key of a lock, and who waits. See [Locks](../concepts/locks.md).

::: stateous.LockState

A notice tells your handler of a change. See [Notices](../concepts/notices.md).

::: stateous.Notice

::: stateous.NoticeKind

Each error of a control plane has `code`, the stable code of its refusal. The HTTP API sends the same codes.

::: stateous.ControlPlaneError

::: stateous.TokenNotFound

::: stateous.TaskNotFound

::: stateous.InvalidContext

::: stateous.InvalidPayload

::: stateous.InvalidArgument

::: stateous.InvalidTokenId

::: stateous.EventNotAllowed

::: stateous.TokenNotActive

::: stateous.TokenLive

::: stateous.TaskNotHeld

::: stateous.AttemptOver

::: stateous.ChildToken

::: stateous.NoHolder

::: stateous.NoHolderLost

::: stateous.GraphConflict

::: stateous.HoldLost

::: stateous.Forbidden

::: stateous.ScopeConflict

A trusted caller can act across every scope with `ALL_SCOPES`. See [Tenancy](../concepts/tenancy.md).

::: stateous.ALL_SCOPES

The authorizer is your function. `Action` names what a caller does.

::: stateous.control.access.Action

::: stateous.control.access.Authorize3

::: stateous.control.access.Authorize4

::: stateous.control.access.Authorize

A four-parameter authorizer gets a `Target`. It names the token, its state, the holder of the task, and for `start` the id given. See [Tenancy](../concepts/tenancy.md).

::: stateous.Target

`holder_of` names the holder of each task call. It runs just before the call's transaction, so a bad value changes nothing. See [Holders](../concepts/holders.md).

::: stateous.control.access.HolderOf

`capacity` gives the limits of each claim: hard capacity that is never exceeded. See [Tenancy](../concepts/tenancy.md#capacity).

::: stateous.Limit

`Serve` is what the function of `stateous serve --app` may return, instead of a `ControlPlane`. Without a `caller`, every HTTP request reaches the authorizer as `None`, the service.

::: stateous.Serve

::: stateous.control.capacity.Capacity

::: stateous.NoticesOff

These errors come from the database, when a control plane opens.

::: stateous.SchemaNotReady

::: stateous.DatabaseHeld

::: stateous.ForeignDatabase
