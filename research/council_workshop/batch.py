"""Run multiple UNSC/UNGA cases across models and summarize outcomes and vote accuracy."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import subprocess
import sys

from claude_runner import CLAUDE_MODELS
from codex_runner import MODELS as CODEX_MODELS

MODELS = CODEX_MODELS + tuple(CLAUDE_MODELS)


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


def _latest_completed_dir(parent: Path, model: str) -> Path | None:
    candidates = [parent / model] + sorted(parent.glob(f"{model}-resume*"))
    for c in reversed(candidates):
        if (c / "result.json").exists():
            return c
    return None


def _run_one(case_path: Path, model: str, args) -> dict:
    case_name = case_path.stem
    case_out = args.out / case_name
    done = _latest_completed_dir(case_out, model)
    if done is not None:
        return summarize_run(case_name, model, done)

    target = case_out / model
    cmd = [
        sys.executable, str(HERE / "run.py"),
        "--case", str(case_path),
        "--model", model,
        "--turn-cap", str(args.turn_cap),
        "--call-timeout", str(args.call_timeout),
    ]
    if args.initial_vote:
        cmd.append("--initial-vote")
    if args.negotiate:
        cmd.append("--negotiate")
    if args.multi_draft:
        cmd.append("--multi-draft")
    if args.codex:
        cmd.extend(["--codex", args.codex])

    if target.exists() and (target / "calls.jsonl").exists():
        attempt = case_out / f"{model}-resume"
        idx = 1
        while attempt.exists():
            idx += 1
            attempt = case_out / f"{model}-resume-{idx}"
        cmd.extend(["--resume-from", str(target), "--out", str(attempt)])
        out_dir = attempt
    else:
        cmd.extend(["--out", str(target)])
        out_dir = target

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip().splitlines()[-1]
        return {"case": case_name, "model": model, "status": "error", "error": err, "run_dir": str(out_dir)}
    return summarize_run(case_name, model, out_dir)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", type=Path, required=True, help="Case JSON files (or directories) to run")
    parser.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    parser.add_argument("--turn-cap", type=int, default=10)
    parser.add_argument("--initial-vote", action="store_true",
                        help="Record private pre-debate baseline votes on the original draft")
    parser.add_argument("--negotiate", action="store_true",
                        help="Enable active informal-consultation prompts")
    parser.add_argument("--multi-draft", action="store_true",
                        help="Allow competing rival drafts (submit_draft) with Rule 32 sequential voting")
    parser.add_argument("--workers", type=int, default=1, help="Parallel runs (default: 1)")
    parser.add_argument("--codex", help="Path to a subscription-capable Codex executable")
    parser.add_argument("--call-timeout", type=int, default=360)
    parser.add_argument("--out", required=True, type=Path, help="Output directory for batch runs")
    args = parser.parse_args()

    case_files = []
    for p in args.cases:
        if p.is_dir():
            case_files.extend(f for f in sorted(p.glob("*.json")) if f.name != "manifest.json")
        else:
            case_files.append(p)

    args.out.mkdir(parents=True, exist_ok=True)
    jobs = [(cp, m) for cp in case_files for m in args.models]
    rows = []
    completed = 0
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(_run_one, cp, m, args): (cp.stem, m) for cp, m in jobs}
        for fut in as_completed(futures):
            row = fut.result()
            rows.append(row)
            completed += 1
            status = row.get("final_outcome") or row.get("status")
            print(f"[{completed}/{len(jobs)}] {row['case']} ({row['model']}): {status}", flush=True)

    rows.sort(key=lambda r: (r["case"], r["model"]))
    summary_path = args.out / "summary.json"
    summary_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")

    ok = [r for r in rows if r.get("status") != "error"]
    errs = [r for r in rows if r.get("status") == "error"]
    matched = sum(r.get("historical_matched") or 0 for r in ok)
    total = sum(r.get("historical_total") or 0 for r in ok)
    print(f"\nCompleted: {len(ok)}/{len(rows)} | Errors: {len(errs)}")
    if total:
        print(f"Historical P5 vote match: {matched}/{total} ({matched / total:.1%})")
    print(f"Summary saved to {summary_path}")


if __name__ == "__main__":
    main()
