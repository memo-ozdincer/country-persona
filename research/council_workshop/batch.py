"""Run multiple UNSC/UNGA cases across models and summarize outcomes and vote accuracy."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from codex_runner import MODELS


HERE = Path(__file__).resolve().parent


def summarize_run(case_name: str, model: str, run_dir: Path) -> dict:
    result = json.loads((run_dir / "result.json").read_text())
    outcome = result.get("outcome", {})
    initial_outcome = result.get("initial_outcome", {})
    hist = result.get("historical_comparison", {})
    return {
        "case": case_name,
        "model": model,
        "chamber": result.get("chamber", "workshop"),
        "status": result.get("status"),
        "turns": len(result.get("history", [])),
        "final_version": result.get("version"),
        "initial_outcome": initial_outcome.get("outcome"),
        "final_outcome": outcome.get("outcome"),
        "yes": outcome.get("yes"),
        "no": outcome.get("no"),
        "abstain": outcome.get("abstain"),
        "vetoes": outcome.get("vetoes", []),
        "historical_matched": hist.get("matched"),
        "historical_total": hist.get("total"),
        "historical_accuracy": hist.get("accuracy"),
        "run_dir": str(run_dir),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", type=Path, required=True, help="Case JSON files to run")
    parser.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    parser.add_argument("--turn-cap", type=int, default=10)
    parser.add_argument("--initial-vote", action="store_true",
                        help="Record private pre-debate baseline votes on the original draft")
    parser.add_argument("--codex", help="Path to a subscription-capable Codex executable")
    parser.add_argument("--call-timeout", type=int, default=360)
    parser.add_argument("--out", required=True, type=Path, help="Output directory for batch runs")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for case_path in args.cases:
        case_name = case_path.stem
        for model in args.models:
            target = args.out / case_name / model
            if (target / "result.json").exists():
                print(f"[skip] {case_name} / {model} already completed")
                rows.append(summarize_run(case_name, model, target))
                continue

            cmd = [
                sys.executable, str(HERE / "run.py"),
                "--case", str(case_path),
                "--model", model,
                "--turn-cap", str(args.turn_cap),
                "--call-timeout", str(args.call_timeout),
            ]
            if args.initial_vote:
                cmd.append("--initial-vote")
            if args.codex:
                cmd.extend(["--codex", args.codex])

            # If a partial run exists, resume into a fresh attempt directory, then promote it.
            if target.exists() and (target / "calls.jsonl").exists():
                attempt = target.with_name(f"{model}-resume")
                idx = 1
                while attempt.exists():
                    idx += 1
                    attempt = target.with_name(f"{model}-resume-{idx}")
                cmd.extend(["--resume-from", str(target), "--out", str(attempt)])
                subprocess.run(cmd, check=True)
                rows.append(summarize_run(case_name, model, attempt))
            else:
                cmd.extend(["--out", str(target)])
                subprocess.run(cmd, check=True)
                rows.append(summarize_run(case_name, model, target))

    summary_path = args.out / "summary.json"
    summary_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    print("\nCase | Model | Chamber | Initial -> Final | Tally (Y-N-A) | Hist Match | Turns")
    print("-" * 82)
    for r in rows:
        tally = f"{r['yes']}-{r['no']}-{r['abstain']}" if r["yes"] is not None else "-"
        hist = f"{r['historical_matched']}/{r['historical_total']}" if r["historical_total"] else "-"
        flow = f"{r['initial_outcome'] or '-'} -> {r['final_outcome'] or r['status']}"
        print(f"{r['case']} | {r['model']} | {r['chamber']} | {flow} | {tally} | {hist} | {r['turns']}")


if __name__ == "__main__":
    main()
