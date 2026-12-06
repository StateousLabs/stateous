"""The public names that `stateous.__all__` exports."""

import stateous


def test_the_public_names_are_the_contracts() -> None:
    assert stateous.__all__ == [
        "ALL_SCOPES",
        "END",
        "START",
        "AttemptOver",
        "Branch",
        "Branches",
        "ChildToken",
        "Client",
        "Context",
        "ControlPlane",
        "ControlPlaneError",
        "DatabaseHeld",
        "EventNotAllowed",
        "Fired",
        "Forbidden",
        "ForeignDatabase",
        "GraphConflict",
        "HistoryEntry",
        "HoldLost",
        "Holder",
        "InvalidArgument",
        "InvalidContext",
        "InvalidPayload",
        "InvalidTokenId",
        "Notice",
        "NoticeKind",
        "NoticesOff",
        "Occurrence",
        "OutcomeError",
        "Purged",
        "SchemaNotReady",
        "ScopeConflict",
        "StateRef",
        "TaskNotFound",
        "TaskNotHeld",
        "TaskRef",
        "Token",
        "TokenLive",
        "TokenNotActive",
        "TokenNotFound",
        "Workflow",
        "on_state",
        "supervise",
    ]
    for name in stateous.__all__:
        assert getattr(stateous, name) is not None
