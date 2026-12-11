"""Tests for export_matches.py. No network: fetches are faked.   Run: pytest -v"""
import httpx

import export_matches as ex
from test_espn import SAMPLE_EVENT

TEAMS = [
    {"name": "Team A", "espn_id": "1", "provider_league": "football/nfl"},
    {"name": "Team B", "espn_id": "2", "provider_league": "football/nfl"},
]


def game(team: str, kickoff: str, opponent: str = "Someone") -> dict:
    return {
        "id": f"{team}-{kickoff}",
        "team": team,
        "opponent": opponent,
        "is_home": True,
        "competition": "NFL",
        "kickoff_utc": kickoff,
        "time_confirmed": True,
    }


def test_collect_team_builds_json_ready_games(monkeypatch):
    monkeypatch.setattr("export_matches.fetch_team_schedule", lambda *a, **k: [SAMPLE_EVENT])
    team = {"name": "Green Bay Packers", "espn_id": "9", "provider_league": "football/nfl"}

    assert ex.collect_team(team) == [
        {
            "id": "9-401873049",
            "team": "Green Bay Packers",
            "opponent": "New England Patriots",
            "is_home": False,
            "competition": "NFL",
            "kickoff_utc": "2026-11-08T21:25:00Z",
            "time_confirmed": True,
        }
    ]


def test_collect_team_skips_events_parse_event_rejects(monkeypatch):
    monkeypatch.setattr("export_matches.fetch_team_schedule", lambda *a, **k: [{"id": "1", "date": "2026-11-08T21:25Z"}])
    team = {"name": "Team A", "espn_id": "1", "provider_league": "football/nfl"}
    assert ex.collect_team(team) == []


def test_matches_are_sorted_by_kickoff_then_team():
    data = {
        "Team A": [game("Team A", "2026-11-09T00:00:00Z")],
        "Team B": [game("Team B", "2026-11-08T00:00:00Z")],
    }
    matches, stale = ex.build_payload(TEAMS, {}, lambda team: data[team["name"]])
    assert [m["team"] for m in matches] == ["Team B", "Team A"]
    assert stale == []


def test_failed_team_keeps_its_previous_games():
    previous = {"matches": [game("Team B", "2026-12-01T00:00:00Z")]}

    def fetch(team):
        if team["name"] == "Team B":
            raise httpx.ConnectError("ESPN is down")
        return [game("Team A", "2026-11-08T00:00:00Z")]

    matches, stale = ex.build_payload(TEAMS, previous, fetch)
    assert stale == ["Team B"]
    assert {m["team"] for m in matches} == {"Team A", "Team B"}


def test_team_with_no_games_now_is_cleared_not_stale():
    previous = {"matches": [game("Team B", "2026-12-01T00:00:00Z")]}
    matches, stale = ex.build_payload(TEAMS, previous, lambda team: [])
    assert matches == []
    assert stale == []


def test_unexpected_data_shape_counts_as_a_failed_team():
    def fetch(team):
        raise KeyError("competitions")

    matches, stale = ex.build_payload(TEAMS, {}, fetch)
    assert stale == ["Team A", "Team B"]

    
def test_collect_team_labels_games_with_their_league_when_event_has_no_name(monkeypatch):
    # SAMPLE_EVENT has no "league" key, like ESPN's NFL (and, we suspect, NBA/NHL) events.
    monkeypatch.setattr("export_matches.fetch_team_schedule", lambda *a, **k: [SAMPLE_EVENT])
    team = {"name": "Some NBA Team", "espn_id": "9", "provider_league": "basketball/nba"}
    assert ex.collect_team(team)[0]["competition"] == "NBA"


def test_event_competition_name_wins_over_the_league_label(monkeypatch):
    event = {**SAMPLE_EVENT, "league": {"name": "Concacaf Nations League"}}
    monkeypatch.setattr("export_matches.fetch_team_schedule", lambda *a, **k: [event])
    team = {"name": "Mexico", "espn_id": "9", "provider_league": "soccer/all"}
    assert ex.collect_team(team)[0]["competition"] == "Concacaf Nations League"