# NFL season year-boundary investigation

Inspected upstream `main` at `1956b9c9fc92b95f4a189c22d7dba5b0986470af`.
The GitHub repository default, `clean-main`, is older and does not contain the
current multi-group/challenges implementation. Local Git cloning failed because
github.com could not be resolved. The local working tree is a source snapshot
retrieved through the GitHub connector, with a local baseline commit; it is not
a clone containing upstream history. History below was inspected through GitHub.
The deployed revision was not independently verified.

## Root cause established before changing application code

`Football_Project/services/schedule_service.py`, in `fetch_games`, fetched the
season-scoped ESPN Core endpoint:

`/seasons/{season_year}/types/{season_type}/events?limit=1000`

It then discarded every event for which `kickoff_mt.year != season_year`.
That equates a kickoff's calendar year with its NFL season. For season 2026,
January/February 2027 events were skipped before `update_schedule` could insert
them. The synthetic December/January week reproduced the exact reported shape:
only the Thursday game survived (1 of 3 games). The postseason fixture returned
zero games instead of two.

The correction removes that calendar-year rejection. Requested season/type,
ESPN's season-scoped collection, and the event's week continue to determine
membership. Kickoff conversion, IDs, week limits, upsert, locking, grading,
confidence handling, scores, and pick-page queries are unchanged.

This establishes an ingestion defect. Actual production row completeness is
**not verified**: no production database access or queries were performed, and
there is no local database copy in this workspace. Games that were already
stored with correct season/type/week would be included by the inspected pages.

## Trace and scope reviewed

| Area | Findings |
| --- | --- |
| Settings | `Settings.season_year`, `season_type`, `current_week` supply both pick pages and the dashboard. No calendar-year cutoff appears in these queries. |
| Select Picks | The current route is `/nfl_picks` (`nfl_picks.html`), not `/select_picks`. It queries all games for configured season/type and selected week, then groups by weekday. |
| See Picks | `/see_picks` joins picked games by season/type/week and active group. `get_unpicked_games_for_week` uses the same game scope; display groups by date without excluding January. |
| Dashboard/group picks | `services/dashboard.py` uses the configured season/type/week. Picks are additionally scoped by group. No kickoff-year filtering found. |
| Standings | `services/leaderboard.py` joins through season/type/week-scoped game IDs and group membership; no calendar-year cutoff. |
| Challenges | `load_eligible_current_week_games` and selected-game validation use Settings season/type/week, then existing per-game locking. |
| Schedule ingestion | `fetch_games` had the defective guard; `update_schedule` upserts stable IDs and does not delete games or picks. |
| Scheduler | Both the scheduled updater and admin refresh call the same `update_schedule`. Scheduled refresh is Tuesday 06:00 Mountain. Settings week sync runs every 15 minutes using games in the configured season/type. It does not change the season year. |
| Score fetching/grading | `auto_fetch_scores` reads Settings, fetches current/previous week and grades by season/type/group. `football_scores.py` sends the requested season year, ESPN season type, and week and updates matching natural game IDs. Unchanged. |
| Caching | The schedule loader caches team names only (`TEAM_CACHE`), not schedule results. `live_scores_cache` is separate from the database-backed pick pages. No schedule-cache invalidation is needed for those pages. |

Searched the reviewed code for `.year`, `date.today`, SQL `extract`, and calendar
date filtering. A current-calendar-year fallback remains in
`get_current_season_context` when Settings is absent; configured pages guard or
read Settings directly. The old `get_current_season_year` helper already maps
January/February to the previous year. Neither is the cause of a mixed week
being truncated while Settings exists.

The separate legacy `get_current_week(season_year, season_type)` helper computes
the maximum non-final game week instead of reading `Settings.current_week`.
Some secondary views and locking helpers still call it. This is a pre-existing
inconsistency, not the calendar-year rejection reproduced here; it was left
unchanged to avoid altering lock/grading behavior in this targeted patch.

## Relevant upstream history

- [d01d26b](https://github.com/stevenbarnes2017/NFL_Football_Pool/commit/d01d26babe575a5489094a5b842465fdb994a78d), January 4, 2026 UTC: added the January/February season-year helper and applied it to automatic score fetching.
- [837d29c](https://github.com/stevenbarnes2017/NFL_Football_Pool/commit/837d29c56238087ae984b7828934a0dd124ca669), January 2026: introduced season year/type on games.
- [abf8839](https://github.com/stevenbarnes2017/NFL_Football_Pool/commit/abf8839d7ed3ea299057c5549285addcca8374a5), June 5, 2026: switched schedule loading to ESPN Core and introduced the bad kickoff-year guard. It is present at the inspected `main` revision.

## Modified files

- `Football_Project/services/schedule_service.py`: remove the calendar-year rejection and explain season membership.
- `tests/test_schedule_year_boundary.py`: four parser regression tests using explicitly synthetic ESPN fixtures.
- `tests/test_picks_year_boundary.py`: seven in-memory integration tests for upsert restoration/idempotency, preservation of existing picks/results/spreads, rendered GET/POST pick pages, picked/unpicked January games, season/type/week isolation, deadline behavior, challenges, and group standings.
- This investigation document.

Synthetic fixtures use Thursday December 31, 2026, Sunday January 3, 2027,
and Monday January 4, 2027 in Mountain time, assigned to one illustrative
regular-season week 17. They are **not assertions about the official schedule**.
Other fixtures cover postseason January/February and UTC/Mountain New Year's.

## Validation performed and limits

The host has Python 3.13, requests and timezone data, but no Flask or SQLAlchemy.
Dependency installation failed; pypi.org DNS resolution is blocked. Docker is
not available here. No application factory, scheduler, real provider, or
production connection was started.

The four parser tests were run against the real schedule module using a
temporary local bootstrap outside the repository, stubbing only package
initialization and unused database imports. ESPN JSON was mocked.

| Check | Result |
| --- | --- |
| Parser tests before correction | 2 failed, 2 passed: regular mixed week returned 1/3; postseason returned 0/2. |
| Same parser tests after correction | 4 passed. |
| Database/pick-page integration suite | **Blocked at import**: `ModuleNotFoundError: No module named 'flask'`. Seven tests are written but not executed. No database/HTTP-page pass is claimed. |
| Python compilation of changed application/test files | Passed. |
| `git diff --check` | Passed. |

In an environment with the application's dependencies installed, run from the
repository root (explicit discovery avoids root `test_email.py`):

```console
python -m unittest discover -s tests -p "test_*year_boundary.py" -v
```

The integration tests use an explicitly configured in-memory SQLite database,
a bare Flask app, fixed January 1 time, mocked ESPN JSON and fail-closed HTTP.
They do not call `create_app`, contact providers, enable jobs, or read
`DATABASE_URL`. Validate them before treating this change as deployment-ready.

## Deployment and data recovery still required

1. Confirm that the deployed code is based on the inspected `main` revision or contains the same guard. Apply this patch to that deployment branch and run the full regression command above in development/CI.
2. Review and approve deployment through the existing GitHub Actions -> Harbor -> GitOps -> ArgoCD workflow. Both web and scheduler images should use the corrected code. Nothing was pushed or deployed by this investigation.
3. Check configured season/type/week using an authorized local production-data copy. Do not set season year to 2027 merely because January games are approaching. A refreshed local copy can distinguish missing rows from incorrectly tagged rows; do not blindly rewrite records.
4. With approval for production writes, run the existing admin schedule refresh using configured season 2026 and season type, including the affected week. The existing updater inserts missing games by stable natural ID and preserves pick IDs/results/spreads. Deployment alone will not restore omitted rows. The Tuesday job is an alternative, but do not wait for it if picks are due sooner.
5. Verify both pick pages and the schedule-update counts. If the partial schedule caused Settings week sync to advance incorrectly, review and correct the configured week with approval. Run the normal odds workflow if restored games lack spreads. Normal score/grading jobs can then process restored games; no manual regrading was performed here.

No schema migration or pick-page schedule-cache purge is needed. Production
database state, production writes, deployment and the seven integration tests
remain outstanding.
