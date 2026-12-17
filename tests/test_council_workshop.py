import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "research" / "council_workshop"))

from chambers import tally_votes
from codex_runner import CodexRunner, MODELS, failure_detail
from meeting import BALLOT, CHAMBER_SPEECH, FLOOR, NON_SPONSOR_SPEECH, SPEECH, Meeting, run_meeting
from replay import replay
from run import HERE, main, simulate


CASE = json.loads((HERE / "climate.json").read_text())
COUNTRIES = list(CASE["delegations"])


def speech(action, version=1, text="Because of the wording."):
    return {"action": action, "version": version, "text": text}


class WorkshopTests(unittest.TestCase):
    def test_revision_clears_acceptances_and_requires_current_version(self):
        m = Meeting(COUNTRIES, CASE["draft"])
        m.apply("GBR", speech("accept"))
        m.apply("IND", speech("propose", text="Invite voluntary reports."))
        self.assertEqual(m.accepted, [])
        with self.assertRaisesRegex(ValueError, "stale"):
            m.apply("FRA", speech("accept", version=1))
        for country in COUNTRIES:
            m.apply(country, speech("accept", version=2))
        self.assertEqual(m.status, "unanimous_acceptance")

    def test_same_poll_snapshot_and_queue_priority(self):
        polls, speakers = [], []

        def decide(country, instruction, public, schema):
            if schema is FLOOR:
                polls.append((country, public["queue"].copy(), len(public["history"])))
                return {"action": "request_floor"}
            self.assertIs(schema, SPEECH)
            speakers.append(country)
            return speech("reply")

        result = run_meeting(CASE, COUNTRIES, 5, decide)
        self.assertEqual(speakers, ["GBR", "IND", "FRA", "GBR", "IND"])
        self.assertEqual(polls[:3], [("IND", [], 1), ("FRA", [], 1), ("GBR", [], 1)])
        self.assertEqual(result["status"], "turn_cap")

    def test_passes_end_discussion_and_ballots_are_private(self):
        def decide(country, instruction, public, schema):
            if schema is FLOOR:
                return {"action": "pass"}
            if schema is BALLOT:
                self.assertNotIn("ballots", public)
                return {"version": 1, "vote": "no", "reason": "Funding is unclear."}
            return speech("ask")

        result = run_meeting(CASE, COUNTRIES, 6, decide, True)
        self.assertEqual(result["status"], "all_passed")
        self.assertEqual(list(result["ballots"]), COUNTRIES)
        self.assertEqual(result["accepted"], [])

    def test_walkout_ends_discussion(self):
        result = run_meeting(CASE, COUNTRIES, 5, lambda *args: speech("walk_away"))
        self.assertEqual(result["status"], "walkout")
        self.assertEqual(len(result["history"]), 1)

    def test_solo_and_independent_information_boundaries(self):
        def decide(country, prompt, schema):
            for role, quotes in CASE["delegations"].items():
                self.assertEqual(quotes[0] in prompt, role == country or country == "analyst")
            return {"text": "Invite contributions.", "reason": "Voluntary participation."}

        for mode, count in (("independent", 3), ("solo", 1)):
            result = simulate(CASE, COUNTRIES, mode, 1, False, decide)
            self.assertEqual(len(result["drafts"]), count)

    def test_delegate_prompt_contains_only_own_source_packet(self):
        def decide(country, prompt, schema):
            for role, quotes in CASE["delegations"].items():
                self.assertEqual(quotes[0] in prompt, role == country)
            return speech("reply") if schema is SPEECH else {"action": "pass"}

        simulate(CASE, COUNTRIES, "meeting", 2, False, decide)

    def test_each_excerpt_comes_from_its_named_speaker(self):
        text = (HERE.parent / "scenario-role-sft-20261017-v1/sources/record-8923.txt").read_text()
        receipt = HERE.parents[1] / "reports/role-contrast-design-20261019-v1.json"
        spans = {r["country"]: r["full_source_span"]
                 for r in json.loads(receipt.read_text())["source"]["statements"]}
        start = text.index("Mr. De Rivière (France) (spoke in French):")
        spans["FRA"] = (start, text.index("Mr. De la Fuente Ramírez (Mexico)", start))
        for country, quotes in CASE["delegations"].items():
            start, end = spans[country]
            for quote in quotes:
                self.assertIn(quote, text[start:end])


class RecoveryTests(unittest.TestCase):
    def test_resume_replaces_only_the_rejected_reply(self):
        with tempfile.TemporaryDirectory() as temp, patch("run.CodexRunner") as provider:
            first, retry = Path(temp) / "first", Path(temp) / "retry"
            runner = provider.return_value
            runner.executable = "/test/codex"
            floor_requests = [{"action": "request_floor"}] * len(COUNTRIES)
            runner.side_effect = [speech("reply"), *floor_requests, speech("accept", version=99)]
            args = ["run.py", "--turn-cap", "2"]
            with patch("sys.argv", args + ["--out", str(first)]), self.assertRaisesRegex(ValueError, "stale"):
                main()
            rejected_log = (first / "calls.jsonl").read_bytes()
            rejected_prompt = runner.call_args
            runner.reset_mock()
            runner.side_effect = [speech("walk_away")]
            with patch("sys.argv", args + ["--resume-from", str(first), "--out", str(retry)]):
                main()
            self.assertEqual(runner.call_args_list, [rejected_prompt])
            self.assertEqual(replay(retry)["status"], "walkout")
            self.assertEqual((first / "calls.jsonl").read_bytes(), rejected_log)

    def test_resume_after_torn_utf8_response_but_reject_corrupt_complete_record(self):
        with tempfile.TemporaryDirectory() as temp, patch("run.CodexRunner") as provider:
            first, retry = Path(temp) / "first", Path(temp) / "retry"
            runner = provider.return_value
            runner.executable = "/test/codex"
            runner.side_effect = [speech("reply"), KeyboardInterrupt()]
            with patch("sys.argv", ["run.py", "--out", str(first)]), self.assertRaises(KeyboardInterrupt):
                main()
            log = first / "calls.jsonl"
            torn = b'{"event":"response","answer":"caf' + bytes([0xc3])
            with log.open("ab") as stream:
                stream.write(torn)
            runner.reset_mock()
            runner.side_effect = [{"action": "pass"}] * len(COUNTRIES)
            args = ["run.py", "--resume-from", str(first), "--out"]
            with patch("sys.argv", args + [str(retry)]):
                main()
            self.assertEqual(runner.call_count, len(COUNTRIES))
            self.assertEqual(replay(retry)["history"][0]["action"], "reply")
            with log.open("ab") as stream:
                stream.write(b'\n')
            with patch("sys.argv", args + [str(Path(temp) / "corrupt")]), self.assertRaises(ValueError):
                main()

    def test_extend_carries_public_turn_and_collects_new_private_ballots(self):
        with tempfile.TemporaryDirectory() as temp, patch("run.CodexRunner") as provider:
            first, longer = Path(temp) / "first", Path(temp) / "longer"
            runner = provider.return_value
            runner.executable = "/test/codex"
            old_vote = {"version": 1, "vote": "no", "reason": "Pilot ballot only."}
            runner.side_effect = [speech("reply"), *[old_vote for _ in COUNTRIES]]
            with patch("sys.argv", ["run.py", "--turn-cap", "1", "--vote", "--out", str(first)]):
                main()

            def new_decision(prompt, schema):
                self.assertNotIn("Pilot ballot only.", prompt)
                if schema is FLOOR:
                    return {"action": "pass"}
                self.assertIs(schema, BALLOT)
                return {"version": 1, "vote": "abstain", "reason": "Final position."}

            runner.side_effect = new_decision
            args = ["run.py", "--extend-from", str(first), "--turn-cap", "2", "--vote", "--out", str(longer)]
            with patch("sys.argv", args):
                main()
            result = replay(longer)
            self.assertEqual(result["history"], replay(first)["history"])
            self.assertEqual(result["status"], "all_passed")
            self.assertTrue(all(b["vote"] == "abstain" for b in result["ballots"].values()))

    def test_resume_preserves_completed_decisions_and_replays_exactly(self):
        with tempfile.TemporaryDirectory() as temp, patch("run.CodexRunner") as provider:
            root = Path(temp)
            runner = provider.return_value
            runner.executable = "/test/codex"
            runner.side_effect = [speech("reply"), RuntimeError("provider timeout")]
            first = root / "partial"
            args = ["run.py", "--out", str(first)]
            with patch("sys.argv", args), self.assertRaisesRegex(RuntimeError, "timeout"):
                main()
            original = (first / "calls.jsonl").read_bytes()
            self.assertFalse((first / "result.json").exists())

            resumed = root / "resumed"
            runner.side_effect = [{"action": "pass"} for _ in COUNTRIES]
            args = ["run.py", "--resume-from", str(first), "--out", str(resumed)]
            with patch("sys.argv", args):
                main()
            self.assertEqual(runner.call_count, 2 + len(COUNTRIES))
            self.assertEqual((first / "calls.jsonl").read_bytes(), original)
            self.assertEqual(replay(resumed)["status"], "all_passed")

            log = resumed / "calls.jsonl"
            log.write_text(log.read_text().replace("You have the floor", "Different prompt", 1))
            with self.assertRaisesRegex(ValueError, "Saved request differs"):
                replay(resumed)


class SubscriptionTests(unittest.TestCase):
    def test_timeout_preserves_provider_error_with_partial_last_event(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "events.jsonl").write_text(
                '{"type":"error","message":"model unavailable"}\n{"type":'
            )
            self.assertEqual(failure_detail(root, ""), "model unavailable")

    @patch("codex_runner.subprocess.run")
    def test_refuses_api_login_before_generation(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "", "Logged in using API key")
        with self.assertRaisesRegex(RuntimeError, "ChatGPT"):
            CodexRunner(MODELS[0], "/path/to/codex")
        self.assertEqual(run.call_count, 1)

    @patch.dict("os.environ", {"OPENAI_API_KEY": "unused", "CODEX_API_KEY": "unused"})
    @patch("codex_runner.subprocess.run")
    def test_subscription_invocation(self, run):
        def fake(command, **kwargs):
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            self.assertNotIn("CODEX_API_KEY", kwargs["env"])
            if "login" in command:
                return subprocess.CompletedProcess(command, 0, "", "Logged in using ChatGPT")
            self.assertIn('forced_login_method="chatgpt"', command)
            self.assertIn(MODELS[1], command)
            Path(kwargs["cwd"], "answer.json").write_text('{"action":"pass"}')
            return subprocess.CompletedProcess(command, 0, "", "")

        run.side_effect = fake
        runner = CodexRunner(MODELS[1], "/path/to/codex")
        self.assertEqual(runner("Choose", FLOOR), {"action": "pass"})


class ChamberTests(unittest.TestCase):
    def test_unsc_veto_abstention_and_quorum_rules(self):
        p5 = ["USA", "GBR", "FRA", "RUS", "CHN"]
        b = lambda votes: {c: {"version": 1, "vote": v, "reason": "r"} for c, v in votes.items()}
        # P5 veto kills draft even with supermajority yes
        vetoed = tally_votes("unsc", p5, b({"USA": "yes", "GBR": "yes", "FRA": "yes", "RUS": "no", "CHN": "yes"}))
        self.assertEqual(vetoed["outcome"], "vetoed")
        self.assertEqual(vetoed["vetoes"], ["RUS"])
        # P5 abstain is NOT a veto
        adopted = tally_votes("unsc", p5, b({"USA": "yes", "GBR": "yes", "FRA": "yes", "RUS": "abstain", "CHN": "abstain"}))
        self.assertEqual(adopted["outcome"], "adopted")
        # Full 15-member council: E10 'no' is not a veto; needs >=9 yes
        council15 = p5 + [f"E{i}" for i in range(1, 11)]
        votes15 = {c: "yes" for c in council15[:9]} | {c: "no" for c in council15[9:]}
        self.assertEqual(tally_votes("unsc", council15, b(votes15))["outcome"], "adopted")
        votes15["E1"] = "abstain"  # drops to 8 yes
        self.assertEqual(tally_votes("unsc", council15, b(votes15))["outcome"], "failed")

    def test_unga_simple_and_two_thirds_majority_ignore_abstentions(self):
        members = ["FRA", "BRA", "CHN", "RUS", "GBR", "IND", "DEU", "USA"]
        b = lambda votes: {c: {"version": 1, "vote": v, "reason": "r"} for c, v in votes.items()}
        # 4 yes, 1 no, 3 abstain -> 4/5 = 80% >= 2/3, no veto even though USA voted no
        votes = {"FRA": "yes", "BRA": "yes", "CHN": "yes", "RUS": "yes",
                 "GBR": "abstain", "IND": "abstain", "DEU": "abstain", "USA": "no"}
        res = tally_votes("unga", members, b(votes), majority="two_thirds")
        self.assertEqual(res["outcome"], "adopted")
        self.assertEqual(res["vetoes"], [])
        # 3 yes, 2 no, 3 abstain -> passes simple, fails two-thirds
        votes["RUS"] = "no"
        self.assertEqual(tally_votes("unga", members, b(votes), majority="simple")["outcome"], "adopted")
        self.assertEqual(tally_votes("unga", members, b(votes), majority="two_thirds")["outcome"], "failed")

    def test_unsc_initial_vote_privacy_history_score_and_extend_replay(self):
        syria = json.loads((HERE / "cases" / "unsc_syria_506.json").read_text())
        countries = ["USA", "GBR", "RUS"]
        with tempfile.TemporaryDirectory() as temp, patch("run.CodexRunner") as provider:
            first, extended = Path(temp) / "first", Path(temp) / "extended"
            runner = provider.return_value
            runner.executable = "/test/codex"
            init_votes = [
                {"version": 1, "vote": "yes", "reason": "SECRET_INIT_USA"},
                {"version": 1, "vote": "yes", "reason": "SECRET_INIT_GBR"},
                {"version": 1, "vote": "no", "reason": "SECRET_INIT_RUS"},
            ]
            final_votes = [
                {"version": 1, "vote": "yes", "reason": "Final yes."},
                {"version": 1, "vote": "yes", "reason": "Final yes."},
                {"version": 1, "vote": "no", "reason": "Russia veto."},
            ]

            def check_no_leak(prompt, schema):
                self.assertNotIn("SECRET_INIT_", prompt)
                if schema is CHAMBER_SPEECH:
                    self.assertNotIn("walk_away", schema["properties"]["action"]["enum"])
                return responses.pop(0)

            responses = [*init_votes, speech("reply"), *final_votes]
            runner.side_effect = check_no_leak
            base_args = [
                "run.py", "--case", str(HERE / "cases" / "unsc_syria_506.json"),
                "--countries", *countries, "--initial-vote",
            ]
            with patch("sys.argv", base_args + ["--turn-cap", "1", "--out", str(first)]):
                main()
            res1 = replay(first)
            self.assertEqual(res1["outcome"]["outcome"], "vetoed")
            self.assertEqual(res1["historical_comparison"]["matched"], 3)
            self.assertEqual(res1["historical_comparison"]["accuracy"], 1.0)

            # Extending a run with --initial-vote must reuse initial votes and collect fresh final ballots
            responses = [{"action": "pass"}] * len(countries) + [
                {"version": 1, "vote": "yes", "reason": "Extended yes."},
                {"version": 1, "vote": "yes", "reason": "Extended yes."},
                {"version": 1, "vote": "abstain", "reason": "Extended abstain."},
            ]
            with patch("sys.argv", base_args + ["--extend-from", str(first), "--turn-cap", "2", "--out", str(extended)]):
                main()
            res2 = replay(extended)
            self.assertEqual(res2["status"], "all_passed")
            self.assertEqual(res2["outcome"]["outcome"], "adopted")
            self.assertEqual(res2["initial_ballots"]["RUS"]["vote"], "no")

    def test_only_sponsor_may_revise_draft_in_formal_chambers(self):
        countries = ["BRA", "RUS", "GBR"]
        m = Meeting(countries, "Nine-month renewal.", chamber="unsc", sponsor="BRA")
        with self.assertRaisesRegex(ValueError, "Only sponsor BRA"):
            m.apply("RUS", speech("propose", text="Six-month renewal."))
        m.apply("BRA", speech("propose", text="Compromise renewal."))
        self.assertEqual(m.version, 2)

        seen_schemas = {}

        def decide(country, instruction, public, schema):
            if schema is FLOOR:
                return {"action": "request_floor"} if country == "RUS" else {"action": "pass"}
            if schema is BALLOT:
                return {"version": public["version"], "vote": "yes", "reason": "ok"}
            seen_schemas[country] = schema
            return speech("reply")

        run_meeting({"draft": "Nine-month renewal."}, countries, 2, decide, chamber="unsc")
        self.assertIs(seen_schemas["BRA"], CHAMBER_SPEECH)
        self.assertIs(seen_schemas["RUS"], NON_SPONSOR_SPEECH)

        # When sponsor is explicitly None (non-participating E10 draft), no delegate gets propose.
        seen_schemas.clear()
        run_meeting({"draft": "E10 ceasefire draft.", "sponsor": None}, countries, 1, decide, chamber="unsc")
        self.assertIs(seen_schemas["BRA"], NON_SPONSOR_SPEECH)

        # Active negotiation mode (--negotiate) uses negotiation instructions for sponsor & non-sponsors.
        seen_instructions = {}

        def neg_decide(country, instruction, public, schema):
            if schema is FLOOR:
                return {"action": "request_floor"} if country == "RUS" else {"action": "pass"}
            if schema is BALLOT:
                return {"version": public["version"], "vote": "yes", "reason": "ok"}
            seen_instructions[country] = instruction
            return speech("reply")

        run_meeting({"draft": "Nine-month renewal.", "sponsor": "BRA"}, countries, 2, neg_decide,
                    chamber="unsc", negotiate=True)
        self.assertIn("closed-door informal consultations", seen_instructions["BRA"])
        self.assertIn("Negotiate concretely", seen_instructions["RUS"])

    def test_multi_draft_submit_and_rule_32_sequential_voting(self):
        countries = ["BRA", "GBR", "RUS"]
        case = {"draft": "Nine-month renewal.", "sponsor": "BRA"}

        def run_with_votes(d1_votes, d2_votes):
            def decide(country, instruction, public, schema):
                if schema is FLOOR:
                    return {"action": "request_floor"} if country == "RUS" and len(public["drafts"]) == 1 else {"action": "pass"}
                if schema is BALLOT:
                    did = public["voting_on_draft"]["id"]
                    v = d1_votes[country] if did == 1 else d2_votes[country]
                    return {"version": public["voting_on_draft"]["version"], "vote": v, "reason": "vote"}
                if country == "BRA":
                    return {"action": "reply", "draft_id": 1, "version": 1, "text": "We back 9 months."}
                return {"action": "submit_draft", "draft_id": 0, "version": 0, "text": "Six-month renewal."}

            return run_meeting(case, countries, 4, decide, chamber="unsc", multi_draft=True)

        # Case A: Draft 1 vetoed by RUS -> Rule 32 moves to Draft 2 (vetoed by GBR)
        res_vetoed = run_with_votes(
            {"BRA": "yes", "GBR": "yes", "RUS": "no"},
            {"BRA": "abstain", "GBR": "no", "RUS": "yes"},
        )
        self.assertEqual(len(res_vetoed["drafts"]), 2)
        self.assertEqual(len(res_vetoed["draft_votes"]), 2)
        self.assertEqual(res_vetoed["draft_votes"][0]["outcome"]["outcome"], "vetoed")
        self.assertEqual(res_vetoed["draft_votes"][1]["outcome"]["outcome"], "vetoed")

        # Case B: Draft 1 adopted -> Rule 32 stops without voting on Draft 2
        res_adopted = run_with_votes(
            {"BRA": "yes", "GBR": "yes", "RUS": "abstain"},
            {"BRA": "no", "GBR": "no", "RUS": "yes"},
        )
        self.assertEqual(len(res_adopted["draft_votes"]), 1)
        self.assertEqual(res_adopted["outcome"]["outcome"], "adopted")


if __name__ == "__main__":
    unittest.main()
