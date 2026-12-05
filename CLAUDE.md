# Scout Sync agent instructions

## Application outline

- The application has two main tasks: keeping game events up to date with a online database ("DBB schedule") and allowing users ("scouters") to assign themselves or others to these games.
- The events are stored in a MariaDB database, which is the source of truth for all event data. It is updated periodically from the DBB schedule, from the UI and from invitations declined in the calendar (the scouter is removed from the event).
- Everything that is variable or a user setting is stored in the database as well: web page title, scouters (name, optional email, active flag), teams with their league scan parameters, schedule leagues (filled by the league scan), arenas, the CalDAV connection and the submit password. Technical settings (database connection, secret key, timezone, port, timeouts, calendar backend, job intervals) stay in the config file.
- The calendar is only used for sending invitations. Each sync pushes the differences between the database and the calendar; if the calendar is not available, only the database is updated. `sync()` returns whether the calendar was updated without errors; when a scheduled sync fails or returns False, the app (`_sync_job` in [scout_sync/app/app.py](scout_sync/app/app.py)) repeats a calendar-only sync every 5 minutes until it succeeds.
- The result of the calls to the online database API may be unreliable, so careful validation is neccessary to avoid incorrect deletion of events.
- The UI displays the list of games and also allows editing and manually adding games
- For games from the DBB schedule only assigning scouters is allowed, for manually created games all properties can be edited.
- The edits from the UI are stored in the database and then pushed to the calendar, the scouters are added as attendants in the calendar events.
- This is just a small private project with a very limited number of users.

## Migration scope

- The app starts from scratch with an empty database and a new, empty CalDAV calendar; existing events are not migrated. A sync deletes every calendar event that is not in the database.
- Invites need to be sent through a WebDAV calendar. This is the calendars only purpose.
- An admin page for the settings stored in the database is planned. Until then they are entered manually with SQL; the passwords with `--set-password`, since they are stored hashed or encrypted.
- Planned features already covered by the schema: guest scouters (scouters without email get no invitation) and highlighting open slots (`required_scouters` of the schedule leagues, copied from `teams.default_required_scouters` by the league scan, and of manual events).
- After the migration is completed, Google support can be dropped.

## Project shape

- The main synchronization orchestration, the `Event` conversion model and the MariaDB storage (`DatabaseHandler`, using PyMySQL) are in [scout_sync/sync/sync.py](scout_sync/sync/sync.py).
- The database schema is [scout_sync/sync/schema.sql](scout_sync/sync/schema.sql). `python -m scout_sync.sync --init-database` creates it in an empty database; `DatabaseHandler` refuses to work with a database whose `schema_version` setting does not match `DatabaseHandler.SCHEMA_VERSION`.
- The DBB league scan ([scout_sync/scan_leagues](scout_sync/scan_leagues)) reads the teams from the database and adds the leagues it finds to the schedule leagues.
- Google authentication and API wrappers are in [scout_sync/sync/google_api.py](scout_sync/sync/google_api.py).
- Flask routes and the background scheduler are in [scout_sync/app/app.py](scout_sync/app/app.py); server-rendered browser templates are under [scout_sync/app/templates](scout_sync/app/templates), with local static assets under [scout_sync/app/web](scout_sync/app/web).
- The frontend uses Jinja fragments, HTMX, and locally served Bootstrap CSS. There is no Node, bundler, or frontend build step.
- Configuration loading is centralized in [scout_sync/config/__init__.py](scout_sync/config/__init__.py).


## Run and validate

- Install dependencies from [requirements.txt](requirements.txt), or use the Poetry metadata in [pyproject.toml](pyproject.toml).
- Run the development app with `python -m scout_sync.app`.
- Run a sync from the live DBB schedule with `python -m scout_sync.sync --from schedule`.
- Run a calendar-only sync from the database with `python -m scout_sync.sync --from database` (`--from cache` is kept as an alias).
- Refresh OAuth credentials with `python -m scout_sync.sync --refresh-credentials`.
- Create the tables in an empty database with `python -m scout_sync.sync --init-database`.
- Store the submit password or the CalDAV password with `python -m scout_sync.sync --set-password submit` or `--set-password caldav` (prompts twice).
- Production uses the command in [Procfile](Procfile).
- Run `python -m pytest` for the configured test suite. There is no formatter or CI configuration; for changes, at minimum compile-check modified Python files and manually exercise the affected CLI or Flask route when credentials/configuration permit.
- The tests use an in-memory database fake ([tests/conftest.py](tests/conftest.py)); [tests/test_database.py](tests/test_database.py) runs against a real MariaDB only if `TEST_DATABASE_HOST`, `TEST_DATABASE_PORT`, `TEST_DATABASE_USER`, `TEST_DATABASE_PASSWORD` and `TEST_DATABASE_NAME` (containing "test") are set. It drops all tables and creates them from `schema.sql`, so never point it at a real database.
- Use flake8 for linting.

## Configuration and safety

- Do not commit, print, or expose credentials. Treat [scout_sync/config/scout_sync.cfg](scout_sync/config/scout_sync.cfg), the local override, and [scout_sync/sync/secrets.json](scout_sync/sync/secrets.json) as sensitive; use the template/local configuration and environment variables for development.
- Configuration is loaded from the package config and supplemented by environment variables including `SECRET_KEY`, `OAUTH_INFO`, `SERVICE_ACCOUNT_INFO` and `DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_NAME`.
- Passwords in the database are never stored in clear text: the `submit_pw` setting is a Werkzeug (scrypt) password hash, the `caldav_password` setting is encrypted with Fernet using the `secret_key` config value (or `SECRET_KEY`), which must never be stored in the database.
- Scouter emails are stored in lower case (enforced by the schema) and matched case-insensitively against calendar attendees; they must be unique, since declines are mapped back to scouters by email.
- Runtime paths such as the log file come from the `[COMMON]` configuration section; do not hard-code them.
- The sync flow has external side effects: database writes, calendar writes (invitations), and DBB HTTP requests. Prefer `--from database` before testing behavior that mutates remote data.
- Preserve event identifiers and `schedule_info`; they are used to correlate DBB records with database and calendar records and to decide whether events are added, updated, or deleted.
- The `invited` flag of the `event_scouters` rows records whether the calendar holds an active invitation for the scouter; only declines of such invitations remove the scouter, so a scouter assigned again after declining is invited again.
- The CalDAV calendar is dedicated to this app; every event in it is treated as managed by the app and may be updated or deleted by a sync.

## Implementation conventions

- Keep changes focused and preserve the existing public entry points and configuration keys.
- Use the informal "du" form for German text in the UI
- Use the existing module-level logging style and explicit UTF-8 for JSON/file I/O.
- Preserve timezone-aware `arrow` values and the configured timezone when creating or parsing events.
- When changing event fields or serialization, review all `Event.from_*` and `Event.as_*` conversions, the `DatabaseHandler` schema and queries, plus the database and calendar diffing in `sync()`.
- Schema changes go into `schema.sql` together with an increased `schema_version` there and in `DatabaseHandler.SCHEMA_VERSION`; existing databases need the matching `ALTER TABLE` statements.
- For web changes, keep the Jinja + HTMX table/edit flow and Bootstrap markup. Verify `GET /list/hx/events`, `GET /list/hx/edit`, `GET /list/hx/edit/row`, and `POST /list/hx/edit` behavior, including validation and password feedback.
- Avoid broad refactors unless requested; this code integrates with remote APIs and relies on configuration-driven behavior.
- When adding or updating docstrings, only describe what the function is currently doing, not why it was changed.
- Avoid creating helper functions that only wrap a few lines of code, if that helper is only called in one place. If helper fuctions are needed, implement them in the most local context possible.
- When parts of the prompt are ambiguous, or when closely following the users instruction would mean large refactors or additions for small edge-cases, confirm with the user before implementing changes.
- Insert a blank line when the indetation level decreases in Python code.
- Don't put a semicolon at the end of lines in JavaScript code.