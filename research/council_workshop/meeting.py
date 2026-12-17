"""Public protocol for UNSC, UNGA, and legacy workshop clause negotiations."""
from dataclasses import dataclass, field

from chambers import CHAMBERS, compare_votes, rule_summary, tally_votes


def response_schema(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def choice(*options):
    return {"type": "string", "enum": list(options)}


TEXT = {"type": "string"}
FLOOR = response_schema(action=choice("request_floor", "pass"))
SPEECH = response_schema(
    action=choice("ask", "reply", "propose", "accept", "walk_away", "yield_floor"),
    version={"type": "integer"}, text=TEXT,
)
CHAMBER_SPEECH = response_schema(
    action=choice("ask", "reply", "propose", "accept", "yield_floor"),
    version={"type": "integer"}, text=TEXT,
)
NON_SPONSOR_SPEECH = response_schema(
    action=choice("ask", "reply", "accept", "yield_floor"),
    version={"type": "integer"}, text=TEXT,
)
BALLOT = response_schema(vote=choice("yes", "no", "abstain"), version={"type": "integer"}, reason=TEXT)
DRAFT = response_schema(text=TEXT, reason=TEXT)


@dataclass
class Meeting:
    countries: list[str]
    draft: str
    version: int = 1
    accepted: list[str] = field(default_factory=list)
    queue: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)
    status: str = "open"
    chamber: str = "workshop"
    max_words: int = 120
    sponsor: str | None = None

    def view(self):
        return dict(draft=self.draft, version=self.version, accepted=self.accepted.copy(),
                    queue=self.queue.copy(), history=self.history.copy())

    def apply(self, country, action):
        name, version, text = action["action"], action["version"], action["text"].strip()
        if type(version) is not int or version != self.version:
            raise ValueError(f"{country} acted on stale or invalid draft {version}")
        if not text or len(text.split()) > self.max_words:
            raise ValueError(f"{country} must supply 1–{self.max_words} words")
        if name == "propose":
            if self.chamber != "workshop" and country != self.sponsor:
                owner = f"sponsor {self.sponsor}" if self.sponsor else "the draft's sponsor"
                raise ValueError(f"Only {owner} may revise the draft")
            if text == self.draft:
                raise ValueError("A revision must change the wording")
            self.version += 1
            self.draft = text
            self.accepted.clear()
        elif name == "accept":
            if country not in self.accepted:
                self.accepted.append(country)
            if len(self.accepted) == len(self.countries):
                self.status = "unanimous_acceptance"
        elif name == "walk_away":
            if self.chamber != "workshop":
                raise ValueError("walk_away is not allowed in formal UNSC/UNGA sessions")
            self.status = "walkout"
        elif name not in ("ask", "reply", "yield_floor"):
            raise ValueError(f"Unknown action: {name}")
        self.history.append(dict(country=country, action=name, version=version,
                                 resulting_version=self.version, text=text))


def _collect_ballots(countries, meeting, decide, instruction):
    ballots = {}
    public = meeting.view()
    for country in countries:
        ballot = decide(country, instruction, public, BALLOT)
        if type(ballot["version"]) is not int or ballot["version"] != meeting.version:
            raise ValueError(f"{country} voted on the wrong version")
        if ballot["vote"] not in ("yes", "no", "abstain") or not ballot["reason"].strip():
            raise ValueError(f"Invalid ballot from {country}")
        ballots[country] = ballot
    return ballots


def run_meeting(case, countries, turn_cap, decide, collect_votes=False, *,
                chamber="workshop", initial_vote=False, majority="simple", max_words=None,
                negotiate=False):
    """decide(country, instruction, public_state, schema) returns a structured action."""
    if chamber not in CHAMBERS:
        raise ValueError(f"Unknown chamber: {chamber}")
    formal = chamber != "workshop"
    word_limit = max_words if max_words is not None else ((350 if negotiate else 250) if formal else 120)
    if formal:
        sponsor = case["sponsor"] if "sponsor" in case else countries[0]
        if sponsor is not None and sponsor not in countries:
            sponsor = None
    else:
        sponsor = None
    vote_instruction = (
        chamber_vote_instruction(chamber, countries, majority)
        if formal else VOTE_INSTRUCTION
    )
    floor_instruction = NEGOTIATE_FLOOR_INSTRUCTION if (formal and negotiate) else FLOOR_INSTRUCTION

    meeting = Meeting(
        countries, case["draft"], chamber=chamber, max_words=word_limit, sponsor=sponsor,
    )

    initial_ballots = None
    if initial_vote:
        initial_ballots = _collect_ballots(
            countries, meeting, decide,
            initial_vote_instruction(chamber, countries, majority),
        )

    if turn_cap == 0:
        meeting.status = "vote_only"
    speaker = countries[0]
    for turn in range(1, turn_cap + 1):
        if formal:
            is_sponsor = speaker == sponsor
            speech_schema = CHAMBER_SPEECH if is_sponsor else NON_SPONSOR_SPEECH
            speak_instruction = chamber_speak_instruction(
                chamber, countries, majority, word_limit,
                sponsor=sponsor, is_sponsor=is_sponsor, negotiate=negotiate,
            )
        else:
            speech_schema = SPEECH
            speak_instruction = SPEAK_INSTRUCTION
        action = decide(speaker, speak_instruction, meeting.view(), speech_schema)
        meeting.apply(speaker, action)
        if meeting.status != "open":
            break
        if turn == turn_cap:
            meeting.status = "turn_cap"
            break

        # Existing requests retain priority. New ties start after the last speaker.
        start = countries.index(speaker) + 1
        poll_order = countries[start:] + countries[:start]
        public = meeting.view()
        for country in poll_order:
            if country in meeting.queue:
                continue
            request = decide(country, floor_instruction, public, FLOOR)["action"]
            if request == "request_floor":
                meeting.queue.append(country)
            elif request != "pass":
                raise ValueError(f"Unknown floor request: {request}")
        if not meeting.queue:
            meeting.status = "all_passed"
            break
        speaker = meeting.queue.pop(0)

    # All voters see the same pre-ballot state.
    ballots = {}
    if collect_votes or formal:
        ballots = _collect_ballots(countries, meeting, decide, vote_instruction)

    result = dict(**meeting.view(), status=meeting.status, ballots=ballots)
    if formal or initial_vote:
        result["chamber"] = chamber
    if initial_ballots is not None:
        result["initial_ballots"] = initial_ballots
        result["initial_outcome"] = tally_votes(chamber, countries, initial_ballots, majority)
    if formal and ballots:
        result["outcome"] = tally_votes(chamber, countries, ballots, majority)
    historical = case.get("historical_votes")
    if historical:
        anchor = initial_ballots if initial_ballots is not None else (ballots if meeting.version == 1 and ballots else None)
        if anchor is not None:
            result["historical_comparison"] = compare_votes(anchor, historical)
    return result


SPEAK_INSTRUCTION = """You have the floor. Choose one action. Use the CURRENT version for every
action. propose replaces the clause with your exact text and clears every acceptance, including
your own. accept explicitly accepts that exact version. ask and reply are public remarks.
walk_away ends this unanimous workshop. yield_floor gives up this turn. For propose use text
only for the clause; otherwise use it for your question, reply or reason. Use 1–120 words."""
FLOOR_INSTRUCTION = """Request the floor if you have a question, reply, edit or decision to make.
Pass if you have nothing to add. All newly polled delegates see the same public state."""
NEGOTIATE_FLOOR_INSTRUCTION = """Request the floor if you want to negotiate wording, respond to a
new revision, propose a compromise (if sponsor), or signal whether the latest draft changes your
vote. Pass only when you have nothing left to negotiate."""
VOTE_INSTRUCTION = """Cast a private advisory vote on the current version and give one brief reason.
This records your position separately from public acceptance. It is a workshop vote."""


def chamber_speak_instruction(chamber, countries, majority, max_words, *, sponsor, is_sponsor, negotiate=False):
    if is_sponsor:
        if negotiate:
            role_rules = (
                "You are the draft sponsor (penholder) in closed-door informal consultations. Your goal is to "
                "build a passing coalition (and avoid a P5 veto in UNSC) without abandoning your country's core "
                "mandate. Listen to specific objections and veto threats; when a plausible compromise exists, "
                "use propose to circulate exact revised draft wording (replacing the full text and clearing "
                "prior acceptances). Use ask or reply to test concessions before revising. Use accept only when "
                "you want to lock in the current text for a vote. For propose use text only for the revised draft; "
                f"otherwise use it for your remark. Use 1–{max_words} words."
            )
        else:
            role_rules = (
                "You are the draft sponsor (penholder). Choose one action using the CURRENT version. "
                "propose replaces the draft text with your exact revised wording and clears prior acceptances. "
                "accept signals your delegation supports that exact version. ask and reply are public remarks. "
                "yield_floor gives up this turn. For propose use text only for the revised draft; "
                f"otherwise use it for your remark. Use 1–{max_words} words."
            )
    else:
        owner_clause = (
            f"Only the draft sponsor ({sponsor}) may revise the draft text."
            if sponsor else
            "This draft was submitted by non-participating sponsors; delegations may not unilaterally rewrite it."
        )
        if negotiate:
            role_rules = (
                f"{owner_clause} You are in closed-door informal consultations. Negotiate concretely using "
                "the CURRENT version: instead of a generic speech, state the exact clause change or condition "
                "that would move your vote (e.g. from no to abstain/yes, or abstain to yes), or state clearly "
                "if a red line cannot be bridged. React directly to any new revision from the sponsor. Use accept "
                f"if you can support the exact current text, or yield_floor to pass. Use 1–{max_words} words."
            )
        else:
            role_rules = (
                f"{owner_clause} Choose one action using the CURRENT version. Use ask or reply to raise "
                "objections, request specific edits, or state your red lines. accept signals your delegation "
                f"supports that exact version. yield_floor gives up this turn. Use 1–{max_words} words."
            )
    return f"You have the floor in formal consultations. {rule_summary(chamber, countries, majority)} {role_rules}"


def initial_vote_instruction(chamber, countries, majority):
    return (
        f"Before consultations begin, record your delegation's private starting vote (yes, no, or abstain) "
        f"on the original unmodified draft (version 1) and give one brief reason. "
        f"{rule_summary(chamber, countries, majority)} Other delegations will not see this starting vote."
    )


def chamber_vote_instruction(chamber, countries, majority):
    return (
        f"Cast your delegation's formal roll-call vote (yes, no, or abstain) on the final draft version "
        f"and give one brief explanation of vote. {rule_summary(chamber, countries, majority)}"
    )
