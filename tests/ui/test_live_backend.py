"""LiveBackend's setup and cleanup, with `scripts.live` replaced by a recording fake (no AWS)."""

import sys
import types

import pytest

from ui.backends import LiveBackend


@pytest.fixture
def fake(monkeypatch):
    log: list[tuple] = []
    mod = types.ModuleType("scripts.live")
    mod.outputs = lambda stack: {  # type: ignore[attr-defined]
        "ClaimCouncil-Security": {"UserPoolId": "pool", "UiClientId": "cli"},
        "ClaimCouncil-Agents": {"OrchestratorRuntimeArn": "arn"},
    }[stack]
    mod.ddb = types.SimpleNamespace(  # type: ignore[attr-defined]
        Table=lambda name: types.SimpleNamespace(
            delete_item=lambda Key: log.append(("delete_item", name, Key["claim_id"]))
        )
    )

    def make_user(pool, client, label, group):
        log.append(("make_user", label, group))
        return {"name": f"u-{label}", "token": "t0", "sub": f"sub-{label}", "pw": "pw"}

    mod.make_user = make_user  # type: ignore[attr-defined]
    mod.assign_claim = lambda c, p, y, claim, sub: (claim, f"POL-{claim}", "orig")  # type: ignore[attr-defined]
    mod.restore_claim = lambda c, p, y, saved: log.append(("restore", saved[0]))  # type: ignore[attr-defined]
    mod.sign_in = lambda pool, client, name, pw: log.append(("sign_in", name)) or "t1"  # type: ignore[attr-defined]
    mod.cog = types.SimpleNamespace(
        admin_delete_user=lambda UserPoolId, Username: log.append(("delete", Username))
    )
    calls: list[tuple] = []
    mod.invoke = lambda arn, tok, payload, session: (  # type: ignore[attr-defined]
        calls.append((tok, payload, session)) or {"status": "completed", "claim_id": "C-NEW"}
    )
    monkeypatch.setitem(sys.modules, "scripts.live", mod)
    import scripts

    monkeypatch.setattr(scripts, "live", mod, raising=False)
    return log, calls


def test_one_user_per_role_and_everything_is_undone_on_close(fake):
    log, calls = fake
    with LiveBackend() as b:
        assert {e[2] for e in log if e[0] == "make_user"} == {
            "claimant",
            "adjuster",
            "senior_adjuster",
        }
        out = b.call("claimant", {"action": "adjudicate", "claim_id": "C-1001"})
        assert out["claim_id"] == "C-NEW"
        assert calls[0][2].startswith("ui-claimant-") and len(calls[0][2]) >= 33
    assert ("delete_item", "claimcouncil-claims", "C-NEW") in log  # a claim the session created
    restored = [e[1] for e in log if e[0] == "restore"]
    assert sorted(restored) == ["C-1001", "C-1002", "C-1003", "C-1004", "C-1005"]
    assert sorted(e[1] for e in log if e[0] == "delete") == [
        "u-ui-adjuster",
        "u-ui-claimant",
        "u-ui-senior",
    ]


def test_close_is_idempotent_and_a_failed_open_cleans_up(fake, monkeypatch):
    log, _ = fake
    b = LiveBackend()
    b.open()
    b.close()
    b.close()
    assert sum(e[0] == "delete" for e in log) == 3

    log.clear()
    mod = sys.modules["scripts.live"]
    state = {"n": 0}
    original = mod.make_user

    def flaky(*a):
        state["n"] += 1
        if state["n"] == 3:
            raise RuntimeError("cognito down")
        return original(*a)

    mod.make_user = flaky
    with pytest.raises(RuntimeError):
        LiveBackend().open()
    assert sum(e[0] == "delete" for e in log) == 2  # the two users that were created


def test_an_old_token_is_refreshed_before_the_call(fake):
    log, calls = fake
    b = LiveBackend().open()
    b._issued["senior"] -= LiveBackend.TOKEN_TTL + 1
    b.call("senior", {"action": "resume"})
    assert ("sign_in", "u-ui-senior") in log and calls[-1][0] == "t1"
    b.close()


def test_a_failing_cleanup_step_does_not_stop_the_rest(fake, capsys):
    log, _ = fake
    mod = sys.modules["scripts.live"]
    b = LiveBackend().open()

    def boom(*_a):
        raise RuntimeError("dynamodb down")

    mod.restore_claim = boom
    b.close()
    assert sum(e[0] == "delete" for e in log) == 3  # users still deleted
    assert "cleanup step(s) failed" in capsys.readouterr().out
