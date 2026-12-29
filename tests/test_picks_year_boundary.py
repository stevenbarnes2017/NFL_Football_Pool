"""In-memory DB and rendered pick-page regression tests; no providers or scheduler."""

import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from flask_login import LoginManager

from Football_Project.extensions import db
from Football_Project.models import Game, GroupMember, Pick, PoolGroup, Settings, User
from Football_Project.routes import main_bp
from Football_Project.services import schedule_service as schedule
from Football_Project.services.challenge_creation_service import load_eligible_current_week_games
from Football_Project.services.leaderboard import get_weekly_leaderboard
from Football_Project.time_utils import fmt_mt
from test_schedule_year_boundary import core_fixture


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        instant = datetime(2027, 1, 1, 18, tzinfo=timezone.utc)
        return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)


class PicksYearBoundaryTests(unittest.TestCase):
    def setUp(self):
        # Use a bare app, never create_app() or DATABASE_URL. No jobs are wired.
        root = Path(__file__).resolve().parents[1] / "Football_Project"
        self.app = Flask(__name__, template_folder=str(root / "templates"))
        self.app.config.update(TESTING=True, SECRET_KEY="test-only",
                               SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
                               SQLALCHEMY_TRACK_MODIFICATIONS=False, WTF_CSRF_ENABLED=False)
        db.init_app(self.app)
        login = LoginManager(self.app)
        login.user_loader(lambda uid: db.session.get(User, int(uid)))
        self.app.register_blueprint(main_bp)
        self.app.add_url_rule("/logout", endpoint="auth.logout", view_func=lambda: "")
        self.app.jinja_env.globals["csrf_token"] = lambda: "test-only"
        self.app.jinja_env.filters["fmt_mt"] = fmt_mt
        self.context = self.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.addCleanup(lambda: db.engine.dispose())
        self.addCleanup(db.session.remove)
        # Fail closed if a tested route unexpectedly tries an HTTP provider.
        network = patch("requests.sessions.Session.request", side_effect=AssertionError("No providers in tests"))
        network.start()
        self.addCleanup(network.stop)
        clock = patch("datetime.datetime", FrozenDatetime)
        clock.start()
        self.addCleanup(clock.stop)
        db.create_all()
        self.settings = Settings(season_year=2026, season_type="REG", current_week=17)
        self.user = User(username="boundary-player", password="test-only", is_admin=False)
        self.group = PoolGroup(name="Boundary Group", slug="boundary-group")
        self.other_group = PoolGroup(name="Other Group", slug="other-boundary-group")
        db.session.add_all([self.settings, self.user, self.group, self.other_group])
        db.session.flush()
        db.session.add(GroupMember(user_id=self.user.id, group_id=self.group.id, role="member", is_active=True))
        db.session.commit()
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["_user_id"] = str(self.user.id)
            session["_fresh"] = True
            session["active_group_id"] = self.group.id
        schedule.TEAM_CACHE.clear()
        self.addCleanup(schedule.TEAM_CACHE.clear)

    def ingest(self):
        fixtures = core_fixture()
        with patch.object(schedule, "fetch_json", side_effect=fixtures.__getitem__):
            return schedule.update_schedule(2026, 2, 17, 17)

    def games(self):
        return Game.query.filter_by(season_year=2026, season_type="REG", week=17).order_by(Game.game_id).all()

    def test_ingestion_restores_missing_january_games_and_is_idempotent(self):
        # Reproduce the old DB state: only Thursday survived ingestion.
        fixtures = core_fixture()
        with patch.object(schedule, "fetch_json", side_effect=fixtures.__getitem__):
            thursday = schedule.fetch_games(2026, 2, 17, 17)[0]
        row = Game(**thursday, spread=3.5, favorite_team=thursday["home_team"],
                   status="STATUS_FINAL", home_team_score=24, away_team_score=17)
        db.session.add(row)
        db.session.flush()
        pick = Pick(user_id=self.user.id, group_id=self.group.id, game_id=row.id,
                    week=17, team_picked=row.home_team, confidence=3, points_earned=3)
        db.session.add(pick)
        db.session.commit()
        row_id, pick_id = row.id, pick.id
        result = self.ingest()
        self.assertEqual((result["inserted"], result["unchanged"], result["failed"]), (2, 1, 0))
        self.assertEqual(len(self.games()), 3)
        again = self.ingest()
        self.assertEqual((again["inserted"], again["updated"], again["unchanged"]), (0, 0, 3))
        self.assertEqual((row.id, pick.id), (row_id, pick_id))
        self.assertEqual((row.spread, row.status, row.home_team_score, row.away_team_score),
                         (3.5, "STATUS_FINAL", 24, 17))
        self.assertEqual((pick.confidence, pick.points_earned, pick.team_picked), (3, 3, row.home_team))

    def test_both_pick_pages_render_entire_week_for_get_and_post(self):
        self.ingest()
        for path in ("/nfl_picks", "/see_picks"):
            for method in ("get", "post"):
                with self.subTest(path=path, method=method):
                    response = getattr(self.client, method)(path, **({"data": {"week": "17"}} if method == "post" else {}))
                    self.assertEqual(response.status_code, 200)
                    html = response.get_data(as_text=True)
                    for game in self.games():
                        self.assertIn(game.home_team, html)
                        self.assertIn(game.away_team, html)
                    self.assertIn("2026", html)

    def test_see_picks_renders_picked_and_unpicked_january_games(self):
        self.ingest()
        january = self.games()[1]
        db.session.add(Pick(user_id=self.user.id, group_id=self.group.id, game_id=january.id,
                            week=17, team_picked=january.home_team, confidence=2))
        db.session.commit()
        html = self.client.get("/see_picks").get_data(as_text=True)
        picked, unpicked = html.split("Games Left to Pick", 1)
        self.assertIn(january.home_team, picked)
        self.assertNotIn(january.home_team, unpicked)
        self.assertIn(self.games()[2].home_team, unpicked)

    def test_both_pick_pages_exclude_other_seasons_types_and_weeks(self):
        self.ingest()
        for year, kind, week in ((2025, "REG", 17), (2026, "POST", 17), (2026, "REG", 18)):
            db.session.add(Game(game_id=f"decoy-{year}-{kind}-{week}", season_year=year,
                                season_type=kind, week=week, home_team="Excluded Home",
                                away_team="Excluded Away", commence_time_mt=datetime(2027, 1, 3, 13)))
        db.session.commit()
        for path in ("/nfl_picks", "/see_picks"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Excluded Home", response.get_data(as_text=True))

    def test_submit_keeps_december_locked_and_january_open(self):
        self.ingest()
        data = {"week": "17", "group_id": str(self.group.id)}
        for i, game in enumerate(self.games(), 1):
            data[f"pick_{game.game_id}"] = game.home_team
            data[f"confidence_{game.game_id}"] = str(i)
        self.assertEqual(self.client.post("/submit_picks", data=data).status_code, 302)
        picks = Pick.query.filter_by(user_id=self.user.id, group_id=self.group.id).all()
        self.assertEqual({p.game_id for p in picks}, {g.id for g in self.games()[1:]})

    def test_january_games_remain_eligible_for_challenges(self):
        self.ingest()
        eligible = load_eligible_current_week_games(self.settings, now_utc=FrozenDatetime.now(timezone.utc))
        self.assertEqual({g.id for g in eligible}, {g.id for g in self.games()[1:]})

    def test_group_standings_include_january_results_without_other_group_picks(self):
        self.ingest()
        january = self.games()[1]
        january.status = "STATUS_FINAL"
        db.session.add_all([
            Pick(user_id=self.user.id, group_id=self.group.id, game_id=january.id,
                 week=17, team_picked=january.home_team, confidence=2, points_earned=2),
            Pick(user_id=self.user.id, group_id=self.other_group.id, game_id=january.id,
                 week=17, team_picked=january.home_team, confidence=3, points_earned=3),
        ])
        db.session.commit()
        _, rows = get_weekly_leaderboard(17, 2026, "REG", self.group.id)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["points"], rows[0]["picks_made"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
