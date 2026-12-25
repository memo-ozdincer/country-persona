"""Chamber voting rules and historical-vote scoring for UNSC, UNGA, and legacy workshops."""
import math

CHAMBERS = ("workshop", "unsc", "unga")
MAJORITIES = ("simple", "two_thirds")
P5 = ("USA", "GBR", "FRA", "RUS", "CHN")


def chamber_role(chamber: str, country: str) -> str:
    if chamber == "unsc":
        return "permanent_member_with_veto" if country in P5 else "elected_member"
    if chamber == "unga":
        return "member_state"
    return "delegate"


def rule_summary(chamber: str, countries: list[str], majority: str = "simple") -> str:
    if chamber == "unsc":
        required = unsc_required_yes(len(countries))
        p5_present = [c for c in countries if c in P5]
        return (
            f"UN Security Council rules: adoption requires at least {required} of {len(countries)} "
            f"'yes' votes and no 'no' vote (veto) from a permanent member ({', '.join(p5_present) or 'none'}). "
            "Abstention by a permanent member is not a veto."
        )
    if chamber == "unga":
        if majority == "two_thirds":
            return (
                "UN General Assembly rules (two-thirds majority, Art. 18): every member has one equal vote "
                "with no veto. Adoption requires at least two-thirds of members voting 'yes' or 'no' "
                "(abstentions do not count toward the denominator)."
            )
        return (
            "UN General Assembly rules (simple majority): every member has one equal vote with no veto. "
            "Adoption requires strictly more 'yes' votes than 'no' votes (abstentions do not count)."
        )
    return "Fictional unanimous workshop: agreement requires every participant to accept the exact draft."


def unsc_required_yes(member_count: int) -> int:
    # Full 15-member UNSC requires 9 affirmative votes (60%). Scale proportionally for smaller panels.
    return 9 if member_count == 15 else math.ceil(0.6 * member_count)


def tally_votes(chamber: str, countries: list[str], ballots: dict[str, dict], majority: str = "simple") -> dict:
    if chamber not in CHAMBERS:
        raise ValueError(f"Unknown chamber: {chamber}")
    counts = {"yes": 0, "no": 0, "abstain": 0}
    for country in countries:
        vote = ballots[country]["vote"]
        if vote not in counts:
            raise ValueError(f"Invalid vote {vote!r} from {country}")
        counts[vote] += 1

    if chamber == "unsc":
        required_yes = unsc_required_yes(len(countries))
        vetoes = [c for c in countries if c in P5 and ballots[c]["vote"] == "no"]
        if vetoes:
            outcome = "vetoed"
        elif counts["yes"] >= required_yes:
            outcome = "adopted"
        else:
            outcome = "failed"
        return {
            "chamber": "unsc",
            "outcome": outcome,
            "yes": counts["yes"],
            "no": counts["no"],
            "abstain": counts["abstain"],
            "required_yes": required_yes,
            "vetoes": vetoes,
        }

    if chamber == "unga":
        if majority not in MAJORITIES:
            raise ValueError(f"Unknown UNGA majority rule: {majority}")
        voting_members = counts["yes"] + counts["no"]
        if voting_members == 0:
            outcome = "failed"
        elif majority == "two_thirds":
            outcome = "adopted" if counts["yes"] * 3 >= 2 * voting_members else "failed"
        else:
            outcome = "adopted" if counts["yes"] > counts["no"] else "failed"
        return {
            "chamber": "unga",
            "majority": majority,
            "outcome": outcome,
            "yes": counts["yes"],
            "no": counts["no"],
            "abstain": counts["abstain"],
            "vetoes": [],
        }

    outcome = "unanimous_yes" if counts["yes"] == len(countries) else "split"
    return {
        "chamber": "workshop",
        "outcome": outcome,
        "yes": counts["yes"],
        "no": counts["no"],
        "abstain": counts["abstain"],
        "vetoes": [],
    }


def compare_votes(ballots: dict[str, dict], historical_votes: dict[str, str]) -> dict:
    """Compare simulated votes against real historical votes on shared countries."""
    shared = [c for c in ballots if c in historical_votes]
    if not shared:
        return {"matched": 0, "total": 0, "accuracy": None, "details": {}}
    details = {}
    matched = 0
    for country in shared:
        predicted = ballots[country]["vote"]
        actual = historical_votes[country]
        ok = predicted == actual
        if ok:
            matched += 1
        details[country] = {"predicted": predicted, "actual": actual, "match": ok}
    return {
        "matched": matched,
        "total": len(shared),
        "accuracy": round(matched / len(shared), 4),
        "details": details,
    }
