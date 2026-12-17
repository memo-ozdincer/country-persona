"""Consume a previous decision log in order, matching the full input at each step."""
import json
from pathlib import Path


class Recording:
    def __init__(self, directory: Path, stop_before_schema=None, *, resume=False,
                 stop_before_final_ballot=False):
        events = []
        seen_non_ballot = False
        with (directory / "calls.jsonl").open("rb") as log:
            for line in log:
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    if resume and not line.endswith(b"\n"):
                        break  # Only an unfinished run can have a torn final write.
                    raise
                if event.get("event") == "request":
                    schema = event.get("schema")
                    if stop_before_schema is not None and schema == stop_before_schema:
                        if not stop_before_final_ballot or seen_non_ballot:
                            break
                    elif schema != stop_before_schema:
                        seen_non_ballot = True
                events.append(event)

        # The runner logs the raw reply before applying it. A terminal error
        # immediately after that reply means it failed. Keep its request so
        # take() checks the exact prompt before the delegate tries again.
        if (resume and len(events) >= 2 and events[-1]["event"] == "error"
                and events[-2]["event"] == "response"):
            del events[-2:]
        self.events = iter(events)

    def take(self, request):
        event = next(self.events, None)
        if event is None:
            return None
        if event != request:
            raise ValueError(f"Saved request differs for {request['country']}")
        response = next(self.events, None)
        if response is None:
            return None  # Interrupted after recording the request.
        if response.get("event") == "error":
            self.require_end()
            return None
        if response.get("event") != "response" or response.get("country") != request["country"]:
            raise ValueError("Saved response does not match its request")
        return response["answer"]

    def require_end(self):
        if next(self.events, None) is not None:
            raise ValueError("Unexpected events after the last decision")


def verify_run(directory, simulate):
    settings = json.loads((directory / "settings.json").read_text())
    recorded = Recording(directory)

    def call(country, prompt, schema):
        request = dict(event="request", country=country, prompt=prompt, schema=schema)
        answer = recorded.take(request)
        if answer is None:
            raise ValueError(f"Missing response for {country}")
        return answer

    kwargs = {}
    for key in ("chamber", "initial_vote", "majority", "negotiate", "multi_draft"):
        if key in settings:
            kwargs[key] = settings[key]
    result = simulate(settings["case"], settings["countries"], settings["mode"],
                      settings["turn_cap"], settings["vote"], call, **kwargs)
    recorded.require_end()
    if result != json.loads((directory / "result.json").read_text()):
        raise ValueError("Replayed outcome differs from saved result")
    return result
