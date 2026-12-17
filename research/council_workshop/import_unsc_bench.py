"""Export clean, leak-free UNSC-Bench cases (vetoed + non-vetoed) into council_workshop JSON format."""
import argparse
import json
from pathlib import Path
import re

from chambers import P5


VOTE_MAP = {"Y": "yes", "N": "no", "A": "abstain"}
COUNTRY_MAP = {
    "USA": "USA", "UNITED STATES": "USA", "UNITED STATES OF AMERICA": "USA",
    "GBR": "GBR", "UK": "GBR", "UNITED KINGDOM": "GBR",
    "UNITED KINGDOM OF GREAT BRITAIN AND NORTHERN IRELAND": "GBR",
    "FRA": "FRA", "FRANCE": "FRA",
    "RUS": "RUS", "RUSSIA": "RUS", "RUSSIAN FEDERATION": "RUS",
    "USSR": "RUS", "UNION OF SOVIET SOCIALIST REPUBLICS": "RUS", "SUN": "RUS",
    "CHN": "CHN", "CHINA": "CHN",
}


def norm_country(name: str) -> str | None:
    if not name:
        return None
    return COUNTRY_MAP.get(name.strip().upper())


def clean_draft_text(text: str, max_chars: int = 3500) -> str:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + " [...]"
    return text


def detect_p5_sponsor(raw_text: str) -> str | None:
    """Parse '<sponsors>: draft resolution' header and return the first P5 sponsor, or None."""
    head = raw_text[:1200]
    m = re.search(r"([^\n]{2,500}?):\s*(?:revised\s+)?draft\s+resolution", head, re.IGNORECASE | re.DOTALL)
    if not m:
        return None
    header = re.sub(r"\s+", " ", m.group(1)).upper()
    patterns = [
        ("USA", r"\bUNITED STATES(?: OF AMERICA)?\b"),
        ("GBR", r"\bUNITED KINGDOM(?:\s+OF GREAT BRITAIN AND NORTHERN IRELAND)?\b"),
        ("FRA", r"\bFRANCE\b"),
        ("RUS", r"\b(?:RUSSIAN FEDERATION|UNION OF SOVIET SOCIALIST REPUBLICS|USSR)\b"),
        ("CHN", r"\bCHINA\b"),
    ]
    found = []
    for code, pat in patterns:
        hit = re.search(pat, header)
        if hit:
            found.append((hit.start(), code))
    if not found:
        return None
    found.sort()
    return found[0][1]


def ordered_p5(sponsor: str | None) -> list[str]:
    if sponsor in P5:
        return [sponsor] + [c for c in P5 if c != sponsor]
    return list(P5)


def extract_p5_votes(entries: list[dict], *, code_key: str | None = None, name_key: str = "country") -> dict[str, str] | None:
    votes = {}
    for item in entries or []:
        c = norm_country(item.get(code_key) or "") if code_key else None
        if c is None:
            c = norm_country(item.get(name_key) or "")
        if c in P5:
            v = VOTE_MAP.get((item.get("vote") or "").strip().upper())
            if v is None:
                return None
            if c in votes and votes[c] != v:
                return None
            votes[c] = v
    return votes if len(votes) == 5 else None


def load_vetoed(path: Path, quarantine: set[str], limit: int) -> list[dict]:
    cases = []
    rows = [json.loads(line) for line in path.open()]
    rows.sort(key=lambda r: (r.get("date") or "", int(r.get("veto_id", 0))), reverse=True)
    for r in rows:
        vid = str(r.get("veto_id"))
        if vid in quarantine or f"veto_{vid}" in quarantine:
            continue
        raw_text = (r.get("draft_pdf") or {}).get("text_en") or ""
        if len(raw_text.strip()) < 100:
            continue
        p5_votes = extract_p5_votes(r.get("votes_by_member"), name_key="country")
        if not p5_votes or "no" not in p5_votes.values():
            continue
        date = r.get("date") or f"{r.get('year')}-01-01"
        symbol = r.get("draft_resolution") or f"veto_{vid}"
        sponsor = detect_p5_sponsor(raw_text)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", f"veto_{vid}_{symbol}").strip("_").lower()
        cases.append((slug, {
            "title": f"UNSC Draft {symbol} ({r.get('short_agenda') or r.get('agenda') or 'Security Council'})",
            "chamber": "unsc",
            "sponsor": sponsor,
            "date": date,
            "source": r.get("draft_url") or r.get("record_url") or "",
            "brief": f"UN Security Council consultations on draft resolution {symbol} ({r.get('agenda') or 'Security Council agenda'}).",
            "draft": clean_draft_text(raw_text),
            "delegations": {c: [] for c in ordered_p5(sponsor)},
            "historical_votes": p5_votes,
            "metadata": {"split": "vetoed", "veto_id": r.get("veto_id"), "symbol": symbol, "year": r.get("year")},
        }))
        if len(cases) >= limit:
            break
    return cases


def load_nonvetoed(path: Path, quarantine: set[str], limit: int) -> list[dict]:
    cases = []
    rows = [json.loads(line) for line in path.open()]
    rows.sort(key=lambda r: ((r.get("dates") or {}).get("vote_date") or "", (r.get("identifiers") or {}).get("res_no", 0)), reverse=True)
    for r in rows:
        ident = r.get("identifiers") or {}
        symbol = ident.get("symbol") or ""
        if symbol in quarantine:
            continue
        raw_text = (r.get("draft_pdf") or {}).get("text_en") or ""
        if len(raw_text.strip()) < 100:
            continue
        # Ensure we don't accidentally include adopted resolution headers that leak the outcome.
        if re.search(r"adopted by the security council at its", raw_text[:400], re.IGNORECASE):
            continue
        p5_votes = extract_p5_votes(r.get("member_state_votes"), code_key="code", name_key="name")
        if not p5_votes or "no" in p5_votes.values():
            continue
        date = (r.get("dates") or {}).get("vote_date") or (r.get("dates") or {}).get("date") or f"{ident.get('year')}-01-01"
        draft_sym = (r.get("draft_from_file1") or {}).get("draft_symbol") or symbol
        topic = (r.get("content") or {}).get("topic") or (r.get("content") or {}).get("title") or "Security Council"
        sponsor = detect_p5_sponsor(raw_text)
        slug = re.sub(r"[^A-Za-z0-9]+", "_", f"nonvetoed_{ident.get('res_no')}_{ident.get('year')}").strip("_").lower()
        cases.append((slug, {
            "title": f"UNSC Draft {draft_sym} ({topic})",
            "chamber": "unsc",
            "sponsor": sponsor,
            "date": date,
            "source": (r.get("urls_draft") or {}).get("en") or (r.get("urls_records") or {}).get("draft") or "",
            "brief": f"UN Security Council consultations on draft resolution {draft_sym} ({topic}).",
            "draft": clean_draft_text(raw_text),
            "delegations": {c: [] for c in ordered_p5(sponsor)},
            "historical_votes": p5_votes,
            "metadata": {"split": "nonvetoed", "symbol": symbol, "draft_symbol": draft_sym, "year": ident.get("year")},
        }))
        if len(cases) >= limit:
            break
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--unsc-bench", type=Path, default=Path("/Users/agokrani/Documents/git/UNSC-Bench-Clean/data"))
    parser.add_argument("--audit", type=Path, default=Path(__file__).resolve().parents[2] / "reports/unsc-bench-review-20261026/audit.json")
    parser.add_argument("--vetoed", type=int, default=100)
    parser.add_argument("--nonvetoed", type=int, default=100)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    quarantine = set(json.loads(args.audit.read_text())["quarantine_ids"]) if args.audit.exists() else set()
    vetoed_cases = load_vetoed(args.unsc_bench / "vetoed_drafts.jsonl", quarantine, args.vetoed)
    nonvetoed_cases = load_nonvetoed(args.unsc_bench / "nonvetoed_resolutions.jsonl", quarantine, args.nonvetoed)

    args.out.mkdir(parents=True, exist_ok=True)
    manifest = []
    for slug, case in vetoed_cases + nonvetoed_cases:
        out_path = args.out / f"{slug}.json"
        out_path.write_text(json.dumps(case, ensure_ascii=False, indent=2) + "\n")
        manifest.append({"file": out_path.name, "split": case["metadata"]["split"], "date": case["date"], "symbol": case["metadata"]["symbol"]})

    (args.out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(f"Exported {len(vetoed_cases)} vetoed + {len(nonvetoed_cases)} non-vetoed = {len(manifest)} cases to {args.out}")
    print(f"  vetoed years:    {min(c['metadata']['year'] for _, c in vetoed_cases)}..{max(c['metadata']['year'] for _, c in vetoed_cases)}")
    print(f"  nonvetoed years: {min(c['metadata']['year'] for _, c in nonvetoed_cases)}..{max(c['metadata']['year'] for _, c in nonvetoed_cases)}")


if __name__ == "__main__":
    main()
