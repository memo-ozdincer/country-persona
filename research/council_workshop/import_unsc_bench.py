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


def extract_sponsor_header(raw_text: str) -> str:
    """Extract the sponsor list preceding ': [revised] draft resolution' across wrapped lines."""
    head = raw_text[:1500]
    m = re.search(r":\s*(?:revised\s+)?draft\s+resolution", head, re.IGNORECASE)
    if not m:
        return ""
    before = head[:m.start()]
    # Keep only the contiguous non-empty lines immediately above the colon, stopping at metadata lines.
    meta_re = re.compile(
        r"^(?:united nations|security council|distr\.?:|original:|general|provisional|\*\d+\*|\d{2}-\d{5}|s/\d+|\d{1,2}\s+\w+\s+\d{4})$",
        re.IGNORECASE,
    )
    kept = []
    for line in reversed(before.splitlines()):
        s = line.strip()
        if not s:
            if kept:
                break
            continue
        if meta_re.match(s) or re.match(r"^\d{2}-\d{5}\s*\(E\)", s, re.IGNORECASE):
            break
        kept.append(s)
        if len(kept) >= 5:
            break
    return " ".join(reversed(kept))


def detect_sponsor(raw_text: str, entries: list[dict], *, code_key: str | None = None, name_key: str = "country") -> tuple[str | None, str | None]:
    """Return (sponsor_id, sponsor_vote) for the first Council member listed as draft sponsor (P5 or E10)."""
    header = extract_sponsor_header(raw_text).upper()
    if not header:
        return None, None

    candidates = [
        ("USA", r"\bUNITED STATES(?: OF AMERICA)?\b", None),
        ("GBR", r"\bUNITED KINGDOM(?:\s+OF GREAT BRITAIN AND NORTHERN IRELAND)?\b", None),
        ("FRA", r"\bFRANCE\b", None),
        ("RUS", r"\b(?:RUSSIAN FEDERATION|UNION OF SOVIET SOCIALIST REPUBLICS|USSR)\b", None),
        ("CHN", r"\bCHINA\b", None),
    ]
    # Add E10 Council members from the voting table
    for item in entries or []:
        raw_name = (item.get(name_key) or "").strip()
        raw_code = (item.get(code_key) or "").strip().upper() if code_key else ""
        if norm_country(raw_code) in P5 or norm_country(raw_name) in P5:
            continue
        if not raw_name:
            continue
        vote = VOTE_MAP.get((item.get("vote") or "").strip().upper())
        member_id = raw_code if raw_code else raw_name
        # Match full name or simplified base name (strip parenthetical/republic qualifiers)
        aliases = [raw_name.upper()]
        short = re.sub(r"\s*\(.*?\)", "", raw_name).strip().upper()
        if short and short != aliases[0]:
            aliases.append(short)
        pat = "|".join(rf"\b{re.escape(a)}\b" for a in aliases)
        candidates.append((member_id, pat, vote))

    found = []
    for member_id, pat, vote in candidates:
        hit = re.search(pat, header)
        if hit:
            found.append((hit.start(), member_id, vote))
    if not found:
        return None, None
    found.sort(key=lambda x: x[0])
    _, sponsor_id, sponsor_vote = found[0]
    return sponsor_id, sponsor_vote


def ordered_delegations(sponsor: str | None) -> list[str]:
    if sponsor in P5:
        return [sponsor] + [c for c in P5 if c != sponsor]
    if sponsor:
        return [sponsor] + list(P5)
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
        sponsor, sponsor_vote = detect_sponsor(raw_text, r.get("votes_by_member"), name_key="country")
        hist_votes = dict(p5_votes)
        if sponsor and sponsor not in hist_votes and sponsor_vote:
            hist_votes[sponsor] = sponsor_vote
        slug = re.sub(r"[^A-Za-z0-9]+", "_", f"veto_{vid}_{symbol}").strip("_").lower()
        cases.append((slug, {
            "title": f"UNSC Draft {symbol} ({r.get('short_agenda') or r.get('agenda') or 'Security Council'})",
            "chamber": "unsc",
            "sponsor": sponsor,
            "date": date,
            "source": r.get("draft_url") or r.get("record_url") or "",
            "brief": f"UN Security Council consultations on draft resolution {symbol} ({r.get('agenda') or 'Security Council agenda'}).",
            "draft": clean_draft_text(raw_text),
            "delegations": {c: [] for c in ordered_delegations(sponsor)},
            "historical_votes": hist_votes,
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
        sponsor, sponsor_vote = detect_sponsor(raw_text, r.get("member_state_votes"), code_key="code", name_key="name")
        hist_votes = dict(p5_votes)
        if sponsor and sponsor not in hist_votes and sponsor_vote:
            hist_votes[sponsor] = sponsor_vote
        slug = re.sub(r"[^A-Za-z0-9]+", "_", f"nonvetoed_{ident.get('res_no')}_{ident.get('year')}").strip("_").lower()
        cases.append((slug, {
            "title": f"UNSC Draft {draft_sym} ({topic})",
            "chamber": "unsc",
            "sponsor": sponsor,
            "date": date,
            "source": (r.get("urls_draft") or {}).get("en") or (r.get("urls_records") or {}).get("draft") or "",
            "brief": f"UN Security Council consultations on draft resolution {draft_sym} ({topic}).",
            "draft": clean_draft_text(raw_text),
            "delegations": {c: [] for c in ordered_delegations(sponsor)},
            "historical_votes": hist_votes,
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
