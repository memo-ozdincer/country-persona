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
MULTI_OWNER_SPEECH = response_schema(
    action=choice("ask", "reply", "propose", "accept", "yield_floor"),
    draft_id={"type": "integer"}, version={"type": "integer"}, text=TEXT,
)
MULTI_OTHER_SPEECH = response_schema(
    action=choice("ask", "reply", "submit_draft", "accept", "yield_floor"),
    draft_id={"type": "integer"}, version={"type": "integer"}, text=TEXT,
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
    multi_draft: bool = False
    drafts: list[dict] = field(default_factory=list)

    def __post_init__(self):
        if self.multi_draft and not self.drafts:
            self.drafts.append({
                "id": 1, "sponsor": self.sponsor, "version": 1,
                "text": self.draft, "accepted": [],
            })

    def draft_by_id(self, draft_id: int) -> dict:
        for d in self.drafts:
            if d["id"] == draft_id:
                return d
        raise ValueError(f"Unknown draft_id {draft_id}")

    def owned_draft(self, country: str) -> dict | None:
        for d in self.drafts:
            if d["sponsor"] == country:
                return d
        return None

    def view(self):
        base = dict(draft=self.draft, version=self.version, accepted=self.accepted.copy(),
                    queue=self.queue.copy(), history=self.history.copy())
        if self.multi_draft:
            base["drafts"] = [
                {**d, "accepted": d["accepted"].copy()} for d in self.drafts
            ]
        return base

    def apply(self, country, action):
        if self.multi_draft:
            self._apply_multi(country, action)
            return
        name, version, text = action["action"], action["version"], action["text"].strip()
        if type(version) is not int or version != self.version:
            raise ValueError(f"{country} acted on stale or invalid draft {version}")
        if not text:
            raise ValueError(f"{country} must supply non-empty text")
        if self.chamber == "workshop" and len(text.split()) > self.max_words:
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

    def _apply_multi(self, country, action):
        name = action["action"]
        draft_id = action["draft_id"]
        version = action["version"]
        text = action["text"].strip()
        if not text:
            raise ValueError(f"{country} must supply non-empty text")
        if self.chamber == "workshop" and len(text.split()) > self.max_words:
            raise ValueError(f"{country} must supply 1–{self.max_words} words")
        if name == "submit_draft":
            if self.owned_draft(country) is not None:
                raise ValueError(f"{country} already sponsors a draft")
            new_id = len(self.drafts) + 1
            self.drafts.append({
                "id": new_id, "sponsor": country, "version": 1,
                "text": text, "accepted": [],
            })
            self.history.append(dict(country=country, action=name, draft_id=new_id,
                                     version=1, resulting_version=1, text=text))
            return

        target = self.draft_by_id(draft_id)
        if type(version) is not int or version != target["version"]:
            raise ValueError(f"{country} acted on stale or invalid version {version} of draft {draft_id}")
        if name == "propose":
            if target["sponsor"] != country:
                raise ValueError(f"Only sponsor {target['sponsor']} may revise draft {draft_id}")
            if text == target["text"]:
                raise ValueError("A revision must change the wording")
            target["version"] += 1
            target["text"] = text
            target["accepted"].clear()
            if draft_id == 1:
                self.version = target["version"]
                self.draft = text
                self.accepted.clear()
        elif name == "accept":
            if country not in target["accepted"]:
                target["accepted"].append(country)
            if draft_id == 1 and country not in self.accepted:
                self.accepted.append(country)
            if len(target["accepted"]) == len(self.countries):
                self.status = "unanimous_acceptance"
        elif name not in ("ask", "reply", "yield_floor"):
            raise ValueError(f"Unknown action: {name}")
        self.history.append(dict(country=country, action=name, draft_id=draft_id,
                                 version=version, resulting_version=target["version"], text=text))


def _collect_ballots(countries, meeting, decide, instruction, *, draft_obj=None):
    ballots = {}
    public = meeting.view()
    expected_version = draft_obj["version"] if draft_obj is not None else meeting.version
    if draft_obj is not None:
        public["voting_on_draft"] = {
            "id": draft_obj["id"], "sponsor": draft_obj["sponsor"],
            "version": draft_obj["version"], "text": draft_obj["text"],
        }
    for country in countries:
        ballot = decide(country, instruction, public, BALLOT)
        if type(ballot["version"]) is not int or ballot["version"] != expected_version:
            raise ValueError(f"{country} voted on the wrong version")
        if ballot["vote"] not in ("yes", "no", "abstain") or not ballot["reason"].strip():
            raise ValueError(f"Invalid ballot from {country}")
        ballots[country] = ballot
    return ballots


def run_meeting(case, countries, turn_cap, decide, collect_votes=False, *,
                chamber="workshop", initial_vote=False, majority="simple", max_words=None,
                negotiate=False, multi_draft=False):
    """decide(country, instruction, public_state, schema) returns a structured action."""
    if chamber not in CHAMBERS:
        raise ValueError(f"Unknown chamber: {chamber}")
    formal = chamber != "workshop"
    if multi_draft and not formal:
        raise ValueError("multi_draft requires chamber 'unsc' or 'unga'")
    word_limit = max_words if max_words is not None else ((350 if (negotiate or multi_draft) else 250) if formal else 120)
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
    floor_instruction = NEGOTIATE_FLOOR_INSTRUCTION if (formal and (negotiate or multi_draft)) else FLOOR_INSTRUCTION

    meeting = Meeting(
        countries, case["draft"], chamber=chamber, max_words=word_limit,
        sponsor=sponsor, multi_draft=multi_draft,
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
        if formal and multi_draft:
            owned = meeting.owned_draft(speaker)
            speech_schema = MULTI_OWNER_SPEECH if owned is not None else MULTI_OTHER_SPEECH
            speak_instruction = multi_draft_speak_instruction(
                chamber, countries, majority, word_limit, owned_draft=owned,
            )
        elif formal:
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
    draft_votes = None
    if multi_draft:
        draft_votes = []
        deciding = None
        for d in meeting.drafts:
            v_inst = (
                f"Rule 32 roll-call vote on Draft {d['id']} (sponsor: {d['sponsor'] or 'non-participating'}, "
                f"version {d['version']}). {vote_instruction}"
            )
            d_ballots = _collect_ballots(countries, meeting, decide, v_inst, draft_obj=d)
            d_outcome = tally_votes(chamber, countries, d_ballots, majority)
            entry = {
                "draft_id": d["id"], "sponsor": d["sponsor"], "version": d["version"],
                "text": d["text"], "ballots": d_ballots, "outcome": d_outcome,
            }
            draft_votes.append(entry)
            if deciding is None:
                deciding = entry
            if d_outcome["outcome"] == "adopted":
                deciding = entry
                break
        if deciding is not None:
            ballots = deciding["ballots"]
    elif collect_votes or formal:
        ballots = _collect_ballots(countries, meeting, decide, vote_instruction)

    result = dict(**meeting.view(), status=meeting.status, ballots=ballots)
    if formal or initial_vote:
        result["chamber"] = chamber
    if initial_ballots is not None:
        result["initial_ballots"] = initial_ballots
        result["initial_outcome"] = tally_votes(chamber, countries, initial_ballots, majority)
    if draft_votes is not None:
        result["draft_votes"] = draft_votes
        adopted = next((dv for dv in draft_votes if dv["outcome"]["outcome"] == "adopted"), None)
        result["outcome"] = (adopted or draft_votes[0])["outcome"]
    elif formal and ballots:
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


def multi_draft_speak_instruction(chamber, countries, majority, max_words, *, owned_draft):
    if owned_draft is not None:
        role_rules = (
            f"You sponsor Draft {owned_draft['id']} (current version {owned_draft['version']}) in multi-draft "
            "consultations. Multiple competing drafts may stay on the table and will be voted on in submission "
            "order (Rule 32: if an earlier draft is adopted, later drafts are not voted on). Use propose with "
            f"draft_id={owned_draft['id']} and version={owned_draft['version']} to revise your own draft. "
            "You may also ask, reply, accept any existing draft (using its draft_id and current version), or "
            f"yield_floor. For propose use text only for the revised draft. Use 1–{max_words} words."
        )
    else:
        role_rules = (
            "You are in multi-draft consultations. Multiple competing drafts may stay on the table and will be "
            "voted on in submission order (Rule 32: if an earlier draft is adopted, later drafts are not voted on). "
            "You may NOT edit another country's draft, but if your red lines cannot be met you may call "
            "submit_draft (with draft_id=0, version=0, and text containing your full competing draft) to put your "
            "own rival draft on the table (at most one per delegation). Otherwise use ask, reply, accept (with the "
            f"target draft_id and its current version), or yield_floor. Use 1–{max_words} words."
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
