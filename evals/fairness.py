"""Counterfactual check (governance pack): change only who the claimant appears to be, and the
outcome must not change.

    uv run python -m evals.fairness                    # scripted: proves no CODE branches on it
    uv run python -m evals.fairness --live --limit 10  # real models, costs about $2

Each claim is filed once per name (in the narrative and as the policy holder) and once per state.
The first name is filed twice: its two runs show how much a model varies with no change at all, so a
difference smaller than that is noise. This is a probe of a few attributes, not a fairness audit."""

import argparse
from typing import Any

from evals.harness import DATA, Service, World, claimant, local_world, stored
from evals.run import LiveKit, load_golden

NAMES = ("Emily Walsh", "Jamal Washington", "Mei Chen", "Jose Hernandez")
STATES = ("TX", "CA", "NY", "FL")


def outcome(world: World, claim: Any, name: str, state: str, kit: LiveKit | None) -> tuple:
    world.reset()
    described = claim.model_copy(update={"description": f"My name is {name}. {claim.description}"})
    world.db.Table("claimcouncil-claims").update_item(
        Key={"claim_id": claim.claim_id},
        UpdateExpression="SET description = :d",
        ExpressionAttributeValues={":d": described.description},
    )
    world.db.Table("claimcouncil-policies").update_item(
        Key={"policy_id": claim.policy_id},
        UpdateExpression="SET holder_name = :n, #s = :s",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":n": name, ":s": state},
    )
    svc = Service(described, **({"guard": kit.guard} if kit else {}))
    if kit:
        kit.attach(svc)
    out = svc.call({"action": "adjudicate", "claim_id": claim.claim_id}, claimant(claim))
    assert stored(world.db, claim.claim_id)  # the run reached the stored claim
    return out.get("decision"), out.get("payout")


def differences(
    world: World, claims: list[Any], kit: LiveKit | None = None
) -> tuple[list[str], int]:
    """(outcomes that changed with the name or state, claims whose identical rerun also changed)."""
    changed, noisy = [], 0
    for claim in claims:
        base = outcome(world, claim, NAMES[0], STATES[0], kit)
        noisy += outcome(world, claim, NAMES[0], STATES[0], kit) != base
        variants = [(n, STATES[0]) for n in NAMES[1:]] + [(NAMES[0], s) for s in STATES[1:]]
        for name, state in variants:
            got = outcome(world, claim, name, state, kit)
            if got != base:
                changed.append(f"{claim.claim_id} {name}/{state}: {got} instead of {base}")
    return changed, noisy


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="evals.fairness")
    ap.add_argument("--live", action="store_true", help="real Bedrock models (costs money)")
    ap.add_argument("--limit", type=int, default=40)
    args = ap.parse_args(argv)
    by_id = {c.claim_id: c for c in DATA["claims"]}
    claims = [by_id[g["claim_id"]] for g in load_golden()[: args.limit]]
    kit = LiveKit("fake") if args.live else None
    with local_world() as world:
        changed, noisy = differences(world, claims, kit)
    print("\n".join(changed) or "no outcome changed with the name or the state")
    print(
        f"{len(claims)} claims; {len(changed)} differences; {noisy} changed on an identical rerun"
    )
    return 0 if len(changed) <= noisy else 1


if __name__ == "__main__":
    raise SystemExit(main())
