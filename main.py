"""Stage 1: sports tracker API with manually entered data.

Run:  fastapi dev main.py   (then open http://127.0.0.1:8000/docs)
Deps: pip install "fastapi[standard]" sqlmodel
"""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from sqlalchemy import UniqueConstraint

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlmodel import Field, Session, SQLModel, create_engine, select

import httpx
from sqlalchemy.exc import IntegrityError
from espn import fetch_team_schedule, parse_event, find_team, current_season, UPCOMING_ONLY_LEAGUES, schedule_league

from pathlib import Path
from fastapi.responses import FileResponse


engine = create_engine("sqlite:///tracker.db", connect_args={"check_same_thread": False})


# ---------- Models ----------
class TeamBase(SQLModel):
    name: str
    sport: str
    league: Optional[str] = None  # national teams play many competitions, so optional
    espn_id: Optional[str] = None
    provider_league: Optional[str] = None


class Team(TeamBase, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)


class TeamCreate(TeamBase):
    pass


class MatchBase(SQLModel):
    opponent: str
    is_home: bool = True
    competition: str
    kickoff_utc: datetime  # must include a timezone offset on input
    time_confirmed: bool = True


class Match(MatchBase, table=True):
    __table_args__ = (UniqueConstraint("team_id", "opponent", "kickoff_utc"),)
    id: Optional[int] = Field(default=None, primary_key=True)
    team_id: int = Field(foreign_key="team.id", index=True)
    external_id: Optional[str] = Field(default=None, index=True)


class MatchCreate(MatchBase):
    pass


class MatchRead(MatchBase):
    id: int
    team_id: int
    kickoff_local: datetime

class MatchUpdate(SQLModel):
    opponent: Optional[str] = None
    is_home: Optional[bool] = None
    competition: Optional[str] = None
    kickoff_utc: Optional[datetime] = None


# ---------- Helpers ----------
def get_session():
    with Session(engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def get_tz(tz: str = Query("UTC", description="IANA name, e.g. America/Mexico_City")) -> ZoneInfo:
    try:
        return ZoneInfo(tz)
    except ZoneInfoNotFoundError:
        raise HTTPException(status_code=400, detail=f"Unknown timezone: {tz}")


TzDep = Annotated[ZoneInfo, Depends(get_tz)]


def to_read(match: Match, tz: ZoneInfo) -> MatchRead:
    # SQLite drops tzinfo, so we store naive UTC and re-attach it on the way out.
    utc = match.kickoff_utc.replace(tzinfo=timezone.utc)
    data = match.model_dump()
    data["kickoff_utc"] = utc
    data["kickoff_local"] = utc.astimezone(tz)
    return MatchRead(**data)


def now_naive_utc() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)

def to_naive_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise HTTPException(status_code=422, detail="kickoff_utc needs a timezone offset, e.g. 2026-11-02T20:00:00Z")
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


# ---------- App ----------
@asynccontextmanager
async def lifespan(app: FastAPI):
    SQLModel.metadata.create_all(engine)
    yield


app = FastAPI(title="Match Tracker", lifespan=lifespan)

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(Path(__file__).parent / "index.html")


# ---------- Teams ----------
@app.post("/teams", response_model=Team, status_code=201)
def create_team(team: TeamCreate, session: SessionDep):
    if team.provider_league and not team.espn_id:
        try:
            found = find_team(team.provider_league, team.name)
        except httpx.HTTPError:
            raise HTTPException(status_code=502, detail="Could not reach ESPN")
        if len(found) != 1:
            raise HTTPException(
                status_code=422,
                detail=f"Expected exactly one ESPN team matching {team.name!r}, found {len(found)}",
            )
        team.espn_id = found[0]["id"]
        team.name = found[0]["displayName"]

    db_team = Team.model_validate(team)
    session.add(db_team)
    session.commit()
    session.refresh(db_team)
    return db_team


@app.get("/teams", response_model=list[Team])
def list_teams(session: SessionDep):
    return session.exec(select(Team)).all()


@app.delete("/teams/{team_id}", status_code=204)
def delete_team(team_id: int, session: SessionDep):
    team = session.get(Team, team_id)
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    for m in session.exec(select(Match).where(Match.team_id == team_id)).all():
        session.delete(m)
    session.delete(team)
    session.commit()


# ---------- Matches ----------
@app.post("/teams/{team_id}/matches", response_model=MatchRead, status_code=201)
def add_match(team_id: int, match: MatchCreate, session: SessionDep, tz: TzDep):
    if not session.get(Team, team_id):
        raise HTTPException(status_code=404, detail="Team not found")
    stored = to_naive_utc(match.kickoff_utc)
    db_match = Match(**match.model_dump(exclude={"kickoff_utc"}), kickoff_utc=stored, team_id=team_id)
    existing = session.exec(
        select(Match).where(
            Match.team_id == team_id,
            Match.opponent == match.opponent,
            Match.kickoff_utc == stored,
        )
    ).first()
    if existing:
        raise HTTPException(status_code=409, detail="Match already exists")
    session.add(db_match)
    session.commit()
    session.refresh(db_match)
    return to_read(db_match, tz)

@app.patch("/teams/{team_id}/matches/{match_id}", response_model=MatchRead)
def update_match(team_id: int, match_id: int, update: MatchUpdate, session: SessionDep, tz:TzDep):
    db_match = session.get(Match, match_id)
    if not db_match or db_match.team_id != team_id:
        raise HTTPException(status_code=404, detail="Match not found")

    changes = update.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(status_code=422, detail="Fields cannot be null")

    if "kickoff_utc" in changes:
        kickoff = changes["kickoff_utc"]
        changes["kickoff_utc"] = to_naive_utc(kickoff)

    if "opponent" in changes or "kickoff_utc" in changes:
        new_opponent = changes.get("opponent", db_match.opponent)
        new_kickoff = changes.get("kickoff_utc", db_match.kickoff_utc)
        existing = session.exec(
            select(Match).where(
                Match.team_id == team_id,
                Match.id != match_id,
                Match.opponent == new_opponent,
                Match.kickoff_utc == new_kickoff
            )
        ).first()
        if existing:
            raise HTTPException(status_code=409, detail="Match already exists")
    
    db_match.sqlmodel_update(changes)
    session.add(db_match)
    session.commit()
    session.refresh(db_match)
    return to_read(db_match, tz)



@app.get("/teams/{team_id}/matches/upcoming", response_model=list[MatchRead])
def team_upcoming(team_id: int, session: SessionDep, tz: TzDep, days: int = Query(30, ge=1, le=365)):
    if not session.get(Team, team_id):
        raise HTTPException(status_code=404, detail="Team not found")
    now = now_naive_utc()
    stmt = (
        select(Match)
        .where(Match.team_id == team_id, Match.kickoff_utc >= now, Match.kickoff_utc <= now + timedelta(days=days))
        .order_by(Match.kickoff_utc)
    )
    return [to_read(m, tz) for m in session.exec(stmt).all()]


@app.get("/matches/upcoming", response_model=list[MatchRead])
def all_upcoming(session: SessionDep, tz: TzDep, days: int = Query(7, ge=1, le=365)):
    now = now_naive_utc()
    stmt = (
        select(Match)
        .where(Match.kickoff_utc >= now, Match.kickoff_utc <= now + timedelta(days=days))
        .order_by(Match.kickoff_utc)
    )
    return [to_read(m, tz) for m in session.exec(stmt).all()]

@app.post("/teams/{team_id}/sync")
def sync_matches(team_id: int, session: SessionDep, season: Optional[int] = Query(None)):
    team = session.get(Team, team_id)
    if not team:
        raise HTTPException(status_code=404, detail="Team not found")
    if not team.espn_id or not team.provider_league:
        raise HTTPException(status_code=404, detail="Team has no provider settings")
    if season is None:
        try:
            season = current_season(team.provider_league)
        except ValueError:
            raise HTTPException(status_code=400, detail="Unknown season convention for this league; pass ?season=")
    try:
        feed = schedule_league(team.provider_league)
        events = fetch_team_schedule(
            feed, team.espn_id, season, 
            fixture=feed in UPCOMING_ONLY_LEAGUES,)
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Could not reach ESPN")
    
    created = updated = skipped = 0

    for raw in events:
        parsed = parse_event(raw, team.espn_id, default_competition(team.provider_league))
        if parsed is None:
            skipped += 1
            continue
        parsed["kickoff_utc"] = to_naive_utc(parsed["kickoff_utc"])

        match = session.exec(
            select(Match).where(
                Match.team_id == team.id,
                Match.external_id == parsed["external_id"]
            )
        ).first()

        if match is None:
            match = session.exec(
                select(Match).where(
                    Match.team_id == team.id,
                    Match.external_id.is_(None),
                    Match.opponent == parsed["opponent"],
                    Match.kickoff_utc == parsed["kickoff_utc"],
                )
            ).first()

        if match:
            match.sqlmodel_update(parsed)
            session.add(match)
            updated += 1
        else:
            session.add(Match(**parsed, team_id=team.id))
            created += 1

    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status_code=409, detail="Sync conflicted with an existing match")

    return {"created": created, "updated": updated, "skipped": skipped}
        