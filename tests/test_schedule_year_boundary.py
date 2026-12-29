"""Synthetic ESPN fixtures: dates are illustrative, not the official NFL schedule."""

import unittest
from unittest.mock import patch

from Football_Project.services import schedule_service as schedule


def core_fixture(season_year=2026, season_type=2, week=17, dates=None):
    """Return deterministic Core API responses for a week spanning New Year's."""
    dates = dates or [
        "2026-12-31T20:00:00Z",  # Thursday, December 31, Mountain time
        "2027-01-03T20:00:00Z",  # Sunday, January 3
        "2027-01-05T01:15:00Z",  # Monday, January 4, Mountain time
    ]
    root = "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl"
    season = f"{root}/seasons/{season_year}/types/{season_type}"
    events = {}
    items = []
    for i, date in enumerate(dates, 1):
        event_ref = f"{root}/events/synthetic-{i}"
        home_ref, away_ref = f"{root}/teams/home-{i}", f"{root}/teams/away-{i}"
        items.append({"$ref": event_ref})
        events[event_ref] = {
            "id": f"synthetic-{i}",
            "date": date,
            "week": {"$ref": f"{season}/weeks/{week}"},
            "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"$ref": home_ref}},
                {"homeAway": "away", "team": {"$ref": away_ref}},
            ]}],
        }
        events[home_ref] = {"displayName": f"Synthetic Home {i}"}
        events[away_ref] = {"displayName": f"Synthetic Away {i}"}
    events[f"{season}/events?limit=1000"] = {"count": len(items), "items": items}
    return events


class ScheduleYearBoundaryTests(unittest.TestCase):
    def setUp(self):
        schedule.TEAM_CACHE.clear()
        self.addCleanup(schedule.TEAM_CACHE.clear)

    def fetch(self, fixtures, year=2026, season_type=2, start=17, end=17):
        with patch.object(schedule, "fetch_json", side_effect=fixtures.__getitem__):
            return schedule.fetch_games(year, season_type, start, end)

    def test_regular_week_keeps_december_and_january_games(self):
        games = self.fetch(core_fixture())
        self.assertEqual(len(games), 3)
        self.assertEqual([g["commence_time_mt"].date().isoformat() for g in games], [
            "2026-12-31", "2027-01-03", "2027-01-04",
        ])
        self.assertEqual({(g["season_year"], g["season_type"], g["week"]) for g in games},
                         {(2026, "REG", 17)})
        self.assertTrue(all(g["game_id"].startswith("2026-S2-W17-") for g in games))

    def test_postseason_in_next_calendar_year_keeps_configured_season(self):
        fixtures = core_fixture(season_type=3, week=1, dates=[
            "2027-01-10T20:00:00Z", "2027-02-15T01:30:00Z",
        ])
        games = self.fetch(fixtures, season_type=3, start=1, end=5)
        self.assertEqual(len(games), 2)
        self.assertEqual({(g["season_year"], g["season_type"]) for g in games}, {(2026, "POST")})

    def test_week_bounds_still_exclude_other_weeks(self):
        self.assertEqual(self.fetch(core_fixture(week=18)), [])

    def test_utc_new_year_keeps_mountain_kickoff_and_season(self):
        games = self.fetch(core_fixture(dates=["2027-01-01T01:15:00Z"]))
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0]["commence_time_mt"].date().isoformat(), "2026-12-31")
        self.assertEqual(games[0]["season_year"], 2026)


if __name__ == "__main__":
    unittest.main()
