"""Fetch upcoming games for every team in teams.json and write docs/matches.json.

Run by a scheduled GitHub Action, or by hand:  python export_matches.py
Needs: pip install httpx
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import httpx

from espn import (
    UPCOMING_ONLY_LEAGUES,
    current_season,
    fetch_team_schedule,
    parse_event,
    schedule_league,
)

ROOT = Path(__file__).parent
TEAMS_FILE = ROOT / "teams.json"
OUTPUT = ROOT / "docs" / "matches.json"

# Things that can go wrong for ONE team without meaning the whole run is bad:
# a network problem, or ESPN changing the shape of its data.
TEAM_ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError)

LEAGUE_LABELS = {"football/nfl": "NFL", "basketball/nba": "NBA", "hockey/nhl": "NHL"}

def default_competition(league_path: str) -> str:
    """Label to use when an event doesn't name its own competition."""
    return LEAGUE_LABELS.get(league_path, league_path.split("/")[-1])

def collect_team(team: dict) -> list[dict]:
    """Return this team's upcoming games as plain, JSON-ready dicts."""
    league = team["provider_league"]
    feed = schedule_league(league)
    events = fetch_team_schedule(
        feed,
        team["espn_id"],
        current_season(league),
        fixture=feed in UPCOMING_ONLY_LEAGUES,
    )
    matches = []
    for raw in events:
        parsed = parse_event(raw, team["espn_id"], default_competition(league))
        if parsed is None:  # finished, or not usable
            continue
        matches.append(
            {
                "id": f"{team['espn_id']}-{parsed['external_id']}",
                "team": team["name"],
                "opponent": parsed["opponent"],
                "is_home": parsed["is_home"],
                "competition": parsed["competition"],
                "kickoff_utc": parsed["kickoff_utc"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                "time_confirmed": parsed["time_confirmed"],
            }
        )
    return matches


def build_payload(
    teams: list[dict],
    previous: dict,
    fetch: Callable[[dict], list[dict]] = collect_team,
) -> tuple[list[dict], list[str]]:
    """Collect games for every team. If one team fails, keep its previous games
    so a temporary ESPN problem never wipes them from the site."""
    matches: list[dict] = []
    stale: list[str] = []
    for team in teams:
        try:
            matches.extend(fetch(team))
        except TEAM_ERRORS as error:
            print(f"WARNING: could not refresh {team['name']}: {error!r}", file=sys.stderr)
            stale.append(team["name"])
            matches.extend(m for m in previous.get("matches", []) if m.get("team") == team["name"])
    matches.sort(key=lambda m: (m["kickoff_utc"], m["team"]))
    return matches, stale


def load_previous(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def without_timestamp(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k != "updated_at"}


def main() -> int:
    teams = json.loads(TEAMS_FILE.read_text(encoding="utf-8"))
    if not teams:
        print("teams.json has no teams.", file=sys.stderr)
        return 1

    previous = load_previous(OUTPUT)
    matches, stale = build_payload(teams, previous)

    if len(stale) == len(teams):
        print("Every team failed to refresh; leaving matches.json as it is.", file=sys.stderr)
        return 1

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "teams": [t["name"] for t in teams],
        "stale_teams": stale,
        "matches": matches,
    }

    # Only rewrite the file when the games changed, so the scheduled job
    # doesn't make a new commit every run.
    if without_timestamp(payload) == without_timestamp(previous):
        print("No changes.")
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(matches)} games for {len(teams)} teams ({len(stale)} stale).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
