"""Tests for espn.py. They use a trimmed copy of a real ESPN event, so they
never touch the network.   Run with:  pytest -v
"""
from datetime import date, datetime, timezone

import pytest

from espn import parse_espn_date, parse_event, find_team, current_season

FAKE_TEAMS = (
    {"id": "9", "displayName": "Green Bay Packers", "shortDisplayName": "Packers",
     "nickname": "Packers", "abbreviation": "GB"},
    {"id": "17", "displayName": "New England Patriots", "shortDisplayName": "Patriots",
     "nickname": "Patriots", "abbreviation": "NE"},
)

def test_find_team_matches_any_name_style(monkeypatch):
    monkeypatch.setattr("espn._fetch_teams", lambda league: FAKE_TEAMS)
    for name in ("Green Bay Packers", "packers", " GB "):
        assert [t["id"] for t in find_team("football/nfl", name)] == ["9"]

def test_find_team_returns_empty_for_unknown_name(monkeypatch):
    monkeypatch.setattr("espn._fetch_teams", lambda league: FAKE_TEAMS)
    assert find_team("football/nfl", "Seattle Mariners") == []


PACKERS_ID = "9"
PATRIOTS_ID = "17"

SAMPLE_EVENT = {
    "id": "401873049",
    "date": "2026-11-08T21:25Z",
    "name": "Green Bay Packers at New England Patriots",
    "competitions": [
        {
            "competitors": [
                {
                    "homeAway": "home",
                    "team": {"id": "17", "displayName": "New England Patriots"},
                },
                {
                    "homeAway": "away",
                    "team": {"id": "9", "displayName": "Green Bay Packers"},
                },
            ]
        }
    ],
}


def test_parse_event_from_away_team_perspective():
    result = parse_event(SAMPLE_EVENT, PACKERS_ID)
    assert result == {
        "external_id": "401873049",
        "opponent": "New England Patriots",
        "is_home": False,
        "competition": "NFL",
        "kickoff_utc": datetime(2026, 11, 8, 21, 25, tzinfo=timezone.utc),
    }


def test_parse_event_from_home_team_perspective():
    result = parse_event(SAMPLE_EVENT, PATRIOTS_ID)
    assert result["opponent"] == "Green Bay Packers"
    assert result["is_home"] is True


def test_parse_event_returns_none_when_team_not_in_game():
    assert parse_event(SAMPLE_EVENT, "999") is None


def test_parse_event_returns_none_without_competitions():
    assert parse_event({"id": "1", "date": "2026-11-08T21:25Z"}, PACKERS_ID) is None


def test_parse_espn_date_without_seconds():
    assert parse_espn_date("2026-11-08T21:25Z") == datetime(2026, 11, 8, 21, 25, tzinfo=timezone.utc)


def test_parse_espn_date_with_seconds():
    assert parse_espn_date("2026-11-08T21:25:30Z") == datetime(2026, 11, 8, 21, 25, 30, tzinfo=timezone.utc)


def test_parse_espn_date_rejects_garbage():
    with pytest.raises(ValueError):
        parse_espn_date("next sunday")

def test_nfl_season_is_start_year_until_march():
    assert current_season("football/nfl", date(2026, 11, 17)) == 2026
    assert current_season("football/nfl", date(2026, 1, 20)) == 2026
    assert current_season("football/nfl", date(2027, 3, 15)) == 2027

def test_nba_season_is_end_year_from_august():
    assert current_season("basketball/nba", date(2026, 11, 17)) == 2027
    assert current_season("basketball/nba", date(2027, 3, 1)) == 2027
    assert current_season("basketball/nba", date(2027, 8, 1)) == 2028

def test_unknown_league_raises():
    with pytest.raises(ValueError):
        current_season("soccer/eng.1")

MEXICO_EVENT = {
    "id": "401929763",
    "date": "2026-11-18T02:30Z",
    "league": {"name": "Concacaf Nations League"},
    "competitions": [{"competitors": [
        {"homeAway": "home", "team": {"id": "203", "displayName": "Mexico"}},
        {"homeAway": "away", "team": {"id": "1038", "displayName": "Jamaica"}},
    ]}],
}

def test_parse_national_team_event_uses_event_competition():
    result = parse_event(MEXICO_EVENT, "203")
    assert result["opponent"] == "Jamaica"
    assert result["is_home"] is True
    assert result["competition"] == "Concacaf Nations League"
    assert result["kickoff_utc"] == datetime(2026, 11, 18, 2, 30, tzinfo=timezone.utc)

def test_parse_event_flags_uncomfirmed_time():
    event = {**MEXICO_EVENT, "timeValid": False}
    assert parse_event(event, "203")["time_confirmed"] is False