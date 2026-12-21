"""scripts/transaction_search.py against fake clients: idempotent, waits for ACTIVE, scoped policy."""

import json

from scripts import transaction_search as ts


class Xray:
    def __init__(self, destination="XRay", statuses=("ACTIVE",)):
        self.destination, self.statuses, self.calls = destination, list(statuses), []

    def get_trace_segment_destination(self):
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {"Destination": self.destination, "Status": status}

    def update_trace_segment_destination(self, Destination):
        self.calls.append(("destination", Destination))
        self.destination = Destination

    def update_indexing_rule(self, **kw):
        self.calls.append(("indexing", kw["Rule"]["Probabilistic"]["DesiredSamplingPercentage"]))


class Logs:
    class exceptions:
        class ResourceNotFoundException(Exception):
            pass

    def __init__(self):
        self.policies = {}

    def put_resource_policy(self, policyName, policyDocument):
        self.policies[policyName] = policyDocument

    def delete_resource_policy(self, policyName):
        if policyName not in self.policies:
            raise self.exceptions.ResourceNotFoundException()
        del self.policies[policyName]


def test_the_policy_lets_only_xray_from_this_account_write_the_two_groups():
    doc = json.loads(ts.policy_document("us-east-1", "123456789012"))
    (stmt,) = doc["Statement"]
    assert stmt["Principal"] == {"Service": "xray.amazonaws.com"}
    assert stmt["Condition"]["StringEquals"]["aws:SourceAccount"] == "123456789012"
    assert len(stmt["Resource"]) == 2 and all(r.endswith(":*") for r in stmt["Resource"])


def test_enable_sets_policy_destination_and_the_free_one_percent_indexing(monkeypatch):
    monkeypatch.setattr(ts.time, "sleep", lambda _s: None)
    logs, xray = Logs(), Xray(statuses=("ACTIVE",))
    xray.destination = "XRay"

    def activate(**kw):
        xray.destination = "CloudWatchLogs"
        xray.statuses = ["PENDING", "PENDING", "ACTIVE"]

    xray.update_trace_segment_destination = activate  # type: ignore[method-assign]
    assert ts.enable(logs, xray, "us-east-1", "123456789012")
    assert ts.POLICY_NAME in logs.policies
    assert ("indexing", 1) in xray.calls


def test_enable_is_idempotent_when_already_on(monkeypatch):
    monkeypatch.setattr(ts.time, "sleep", lambda _s: None)
    xray = Xray(destination="CloudWatchLogs")
    assert ts.enable(Logs(), xray, "us-east-1", "123456789012")
    assert not any(c[0] == "destination" for c in xray.calls)  # nothing to switch


def test_disable_restores_xray_and_removes_the_policy(monkeypatch):
    monkeypatch.setattr(ts.time, "sleep", lambda _s: None)
    logs, xray = Logs(), Xray(destination="CloudWatchLogs")
    logs.policies[ts.POLICY_NAME] = "{}"
    assert ts.disable(logs, xray)
    assert ("destination", "XRay") in xray.calls and not logs.policies
    assert ts.disable(logs, xray)  # a second run (policy already gone) still succeeds


def test_it_gives_up_instead_of_waiting_forever(monkeypatch):
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(ts.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(ts.time, "sleep", lambda _s: None)
    assert not ts.wait_active(
        Xray(destination="CloudWatchLogs", statuses=("PENDING",)), "CloudWatchLogs"
    )
