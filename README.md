# Scout Sync

Scout Sync keeps a list of home games up to date with the schedules of the German
basketball federation (DBB) and lets scouters assign themselves or others to these games.
The games are stored in a MariaDB database. Assigned scouters receive calendar invitations
through a CalDAV calendar, and a declined invitation removes the scouter from the game.

- [Sync flow](#sync-flow)
- [Database management](#database-management)
- [App layout](#app-layout)
- [Configuration](#configuration)
- [Running the app](#running-the-app)

## Sync flow

![Sync flow: the DBB schedule, the web page and declined invitations update the database, the database updates the calendar](sync_flow.svg)

The database is the source of truth for all game data. It is changed from three sides:

- **DBB schedule:** the home games of the configured leagues are downloaded and added,
  updated or deleted.
- **Web page:** scouters are assigned, and manual games are added, edited or deleted.
- **Calendar:** scouters who decline their invitation are removed from the game.

The calendar is only used to send the invitations. Each sync pushes the differences between
the database and the calendar to the calendar.

### When a sync runs

| Trigger | Runs |
|---|---|
| Every `[SYNC_JOB] interval` minutes (first run 10 seconds after the start) | full sync: DBB schedule, then calendar |
| A save on the web page that changed something | calendar-only sync, immediately |
| A sync that failed or could not update the calendar completely | calendar-only sync after `[SYNC_JOB] calendar_retry_interval` minutes (default 5), repeated until it succeeds |
| Every `[SCAN_LEAGUES_JOB] interval` minutes (first run 1 minute after the start) | league scan, see [Leagues and the league scan](#leagues-and-the-league-scan) |
| `python -m scout_sync.sync --from schedule` / `--from database` | full / calendar-only sync from the command line |

The jobs run in the background scheduler of the web app (`app_startup()` in
[scout_sync/app/app.py](scout_sync/app/app.py)). A sync takes a lock in the database, so two
syncs never run at the same time, not even from different processes. A sync waits up to five
minutes for the lock and is skipped after that.

### What a sync does

`sync()` in [scout_sync/sync/sync.py](scout_sync/sync/sync.py):

1. **Prepare:** connect to the database, take the sync lock, read the scouters (names and
   emails) and the CalDAV settings.
2. **Schedule step** (full sync only, skipped while the database has no schedule leagues):
   1. Download the schedule of every schedule league and pick the home games of the league's
      team (matched by the team's `team_permanent_id` or the league's `team_season_id`).
   2. Download the details of each of these games. Cancelled games are left out.
   3. Compare the games with the database: new games are added, changed games are updated
      (date, location, league, opponent, DBB ids). The assigned scouters are never touched.
   4. Games of the schedule that are no longer listed are deleted from the database, unless
      their league or game could not be downloaded or read (see below). Manual games are
      never deleted.
   5. All database changes of this step are saved in one transaction.
3. **Calendar step:**
   1. Connect to the calendar and read all its events. If the calendar is not available, the
      sync stops here. The database changes are kept and the calendar catches up later.
   2. Remove scouters who declined their invitation from the database games.
   3. Compare the database with the calendar: missing events are added, different events are
      updated, and calendar events without a game in the database are deleted.
   4. Record which scouters now have an active invitation (the `invited` flag).
4. **Result:** the sync returns `True` if every calendar operation succeeded. Otherwise the app
   schedules the calendar retry.

### Protection against unreliable DBB data

The DBB API sometimes returns incomplete data. To avoid deleting games by mistake:

- A league whose schedule cannot be downloaded or has no readable match list counts as
  failed. Its games stay in the database.
- A game whose entry in the league schedule or whose details cannot be read counts as failed
  and stays in the database.
- Games without DBB ids (manual games) are never deleted by a sync.
- While there are no schedule leagues in the database, nothing is downloaded and nothing is
  deleted.

Removing a schedule league from the database does delete its games with the next full sync,
because they are no longer part of any downloaded schedule.

### Declined invitations

Declines are not pushed to the app. Each sync reads the calendar and looks at the response
status of every attendee. This only works if the CalDAV server records the replies in the
organizer's copy of the event. Scouters with an account on the same server reply internally.
External scouters (Gmail, Outlook, …) reply by email to the organizer address, the CalDAV
username, and only servers that process these emails update the calendar. Check this with
your server before relying on it.

A scouter is removed only if the declined invitation is their current one. The `invited`
flag of an assignment records whether the calendar held an active invitation at the last
sync. So a scouter who is assigned again after declining is invited again instead of being
removed right away.

### Calendar outages

- A failed connection, a lost connection or an error while reading the calendar never blocks
  the database: the schedule step and web edits are saved anyway.
- An event the server rejects is logged and skipped, the other events are still written.
- With CalDAV, a connection error stops the remaining calendar operations of this sync.
- Everything that was not written is pushed by the next sync, because each sync compares the
  whole database with the whole calendar. The retry job makes sure that the next sync comes
  within `calendar_retry_interval` minutes.

### Calendar events

Each game becomes one event in the calendar:

- title `Scouting <league>`, the opponent as description, the location, two hours long, with
  a reminder six hours before the start
- the CalDAV username as organizer and the scouters with an email as attendees
- future games ask the attendees for a reply, so the server sends invitations; past games are
  written as accepted without invitations
- the DBB ids as `X-MATCH-ID` and `X-LEAGUE-ID`, and an increased `SEQUENCE` on every update

Use a calendar that is dedicated to the app: every event in the CalDAV calendar is treated as
managed by the app and may be updated or deleted. An empty database therefore leads to an
empty calendar.

The Google calendar backend (`calendar_backend = google`) is still available until the switch
to CalDAV is completed. It only manages events it created itself.

## Database management

The app needs a MariaDB database. The connection is set in the `[DATABASE]` section of the
config file or with the `DATABASE_*` environment variables.

### Setting up a new database

1. Generate a secret key for the encrypted passwords and set it as environment variable
   `SECRET_KEY` (or as `secret_key` in `[COMMON]`):

   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

2. Create the tables in the empty database:

   ```bash
   python -m scout_sync.sync --init-database
   ```

3. Enter the settings, scouters, teams and arenas, for example with the `mariadb` client
   (see [Entering data](#entering-data)).
4. Store the password for saving on the web page and the CalDAV password. Both commands ask
   for the password twice:

   ```bash
   python -m scout_sync.sync --set-password submit
   ```

   ```bash
   python -m scout_sync.sync --set-password caldav
   ```

5. Find the leagues of the teams and run the first full sync:

   ```bash
   python -m scout_sync.scan_leagues
   ```

   ```bash
   python -m scout_sync.sync --from schedule
   ```

The schema is defined in [scout_sync/sync/schema.sql](scout_sync/sync/schema.sql).
`--init-database` refuses to run if the database already contains tables. The app and the
sync refuse to work with a database that is not initialised or has a different schema
version.

### Tables

| Table | Contents |
|---|---|
| `settings` | name/value pairs, see below |
| `scouters` | name (unique), email (optional, unique, lower case), `active` flag |
| `teams` | name, DBB `team_permanent_id`, the league scan parameters, `default_required_scouters` |
| `schedule_leagues` | league name, DBB `league_id`, team, optional DBB `team_season_id`, `required_scouters` |
| `arenas` | DBB arena (spielfeld) id and the name shown as location |
| `events` | the games: date and time (UTC), location, league, opponent, DBB ids, schedule league, `required_scouters` for manual games |
| `event_scouters` | assignments of scouters to games with the `invited` flag |

| Setting | Meaning |
|---|---|
| `schema_version` | version of the schema, must match `DatabaseHandler.SCHEMA_VERSION` |
| `title` | title of the web page |
| `scan_token` | `token` parameter of the DBB league list request (JSON value) |
| `submit_pw` | password hash for saving on the web page, set with `--set-password submit` |
| `caldav_url`, `caldav_calendar_name`, `caldav_username` | CalDAV connection; the username is also the organizer of the events |
| `caldav_password` | encrypted CalDAV password, set with `--set-password caldav` |

Changes to the data take effect without a restart: the web page reads the settings and
scouters with every request, the sync reads them at every run.

### Entering data

There is no admin page yet, so the data is entered with SQL:

```sql
UPDATE settings SET value = 'Scouting 2026/27' WHERE name = 'title';
INSERT INTO settings (name, value) VALUES
    ('caldav_url', 'https://caldav.example.com/'),
    ('caldav_calendar_name', 'Scouting'),
    ('caldav_username', 'scouting@example.com');

INSERT INTO scouters (name, email) VALUES
    ('Alice', 'alice@example.com'),
    ('Guest', NULL);

INSERT INTO teams (name, team_permanent_id, verband_ids, ligatyp_ids, akg_geschlecht_ids,
                   altersklasse_ids, spielklasse_ids, default_required_scouters)
    VALUES ('BBL', 163079, '[]', '[]', '[]', '[]', '[]', 2);

INSERT INTO arenas (id, name) VALUES (106934, 'Arena');
```

Things to know:

- **Scouters:** emails must be lower case and unique, because declines are matched to the
  scouters by email. Scouters without an email can be assigned but get no invitations. A
  scouter with assignments cannot be deleted; set `active = FALSE` instead. Inactive scouters
  are not offered for new assignments, but their existing assignments stay.
- **Teams:** the id lists are JSON arrays and are sent unchanged to the DBB league list
  request. Teams without `team_permanent_id` are not scanned. A team with schedule leagues
  cannot be deleted.
- **Schedule leagues:** they are normally added by the league scan. Manual rows are possible,
  e.g. to match a team by `team_season_id`. Renaming a league changes the league name of its
  games with the next full sync.
- **Events:** prefer the web page for changes. Events deleted in the database are deleted from
  the calendar with the next sync, which can send cancellations to the scouters.

### Leagues and the league scan

`python -m scout_sync.scan_leagues`, also run by the `[SCAN_LEAGUES_JOB]`, asks the DBB league
list for every team with a `team_permanent_id`. It uses the team's id lists and the
`scan_token` setting, and adds every league with home games of the team that is not stored
yet. New leagues get the team name as league name and the team's
`default_required_scouters`.

The `required_scouters` values are not used by the web page yet. They are prepared for
highlighting games with open slots.

### Passwords and secrets

- `submit_pw` is a password hash (scrypt), the password itself is never stored.
- `caldav_password` is encrypted with the secret key. The key is only in the environment or
  the config file, never in the database, so a copy of the database does not reveal the
  password. If the key is lost, generate a new one and set the CalDAV password again.
- Keep the database password, the secret key and the Google credentials out of the
  repository: set them as environment variables, e.g. in the settings of the hosting platform.
- If your CalDAV server supports app passwords, use one for this account.

### Changing the schema

1. Change [schema.sql](scout_sync/sync/schema.sql) and increase the `schema_version` value in
   it and `DatabaseHandler.SCHEMA_VERSION` in [sync.py](scout_sync/sync/sync.py).
2. Update the queries in `DatabaseHandler` and the in-memory fake in
   [tests/conftest.py](tests/conftest.py).
3. Write the `ALTER TABLE` statements for existing databases, including
   `UPDATE settings SET value = '<new version>' WHERE name = 'schema_version'`, and run them
   before deploying the new code.

### Backups

The database is the only complete copy of the assignments: the calendar is overwritten from
the database and is not a backup. Back up the database regularly, for example with

```bash
mariadb-dump --single-transaction <database name> > scout_sync_backup.sql
```

### Testing against a real database

The test suite uses an in-memory fake of the database. The tests in
[tests/test_database.py](tests/test_database.py) run against a real MariaDB if the
`TEST_DATABASE_*` variables are set. They drop all tables of that database, so the database
name must contain `test`; never point them at the production database. A local MariaDB server
is enough.

On Debian or Ubuntu, install the server package and create a test database and user:

```bash
sudo apt install mariadb-server
```

```bash
sudo mariadb -e "CREATE DATABASE scout_sync_test; CREATE USER 'scout'@'127.0.0.1' IDENTIFIED BY 'test-password'; GRANT ALL ON scout_sync_test.* TO 'scout'@'127.0.0.1'"
```

The package starts the server at boot, listening only on 127.0.0.1. To run it only when
needed, disable the autostart with `sudo systemctl disable --now mariadb` and start it with
`sudo systemctl start mariadb` before testing.

To test with the exact MariaDB version of the production server, start a container instead,
with `11.4` replaced by that version (with Podman, replace `docker` by `podman` and the image
by `docker.io/library/mariadb:<version>`):

```bash
docker run --rm -d --name scout-sync-test-db -p 127.0.0.1:3306:3306 -e MARIADB_RANDOM_ROOT_PASSWORD=1 -e MARIADB_DATABASE=scout_sync_test -e MARIADB_USER=scout -e MARIADB_PASSWORD=test-password mariadb:11.4
```

Then run the database tests:

```bash
TEST_DATABASE_HOST=127.0.0.1 TEST_DATABASE_USER=scout TEST_DATABASE_PASSWORD=test-password TEST_DATABASE_NAME=scout_sync_test python -m pytest tests/test_database.py
```

The same server can also hold a separate development database for running the app locally:
create a second database and user as above (for example `scout_sync_dev`), set them in the
`[DATABASE]` section or the `DATABASE_*` variables and continue with
[Setting up a new database](#setting-up-a-new-database).

## App layout

```
scout_sync/
├── app/
│   ├── app.py              Flask routes, saving edits, sync jobs and scheduler (app_startup)
│   ├── templates/          Jinja page shell and HTMX fragments
│   └── web/                static files served under /list (Bootstrap CSS, HTMX, scripts)
├── sync/
│   ├── sync.py             Event model, DBB, calendar and database handlers, sync()
│   ├── schema.sql          database schema
│   ├── google_api.py       Google Calendar API wrapper (legacy backend)
│   └── __main__.py         command line interface
├── scan_leagues/           DBB league scan
└── config/                 loading of the config file, config template
tests/                      pytest suite
Procfile                    production command
sync_flow.svg               sync flow diagram
```

### Sync module

[scout_sync/sync/sync.py](scout_sync/sync/sync.py) contains:

- `Event`: a game, converted between the DBB schedule, the calendar formats (CalDAV and
  Google) and the JSON used by the web page.
- `ScheduleHandler`: downloads and validates the DBB schedules.
- `CalDavHandler` and `CalendarHandler` (Google): read and write calendar events.
- `DatabaseHandler`: all database access, used as context manager.
- `sync()`: the sync flow described above.

### Web app

The web page is rendered on the server with Jinja templates and updated with HTMX. Bootstrap
CSS and HTMX are served locally; there is no Node, bundler or build step.

| Route | Purpose |
|---|---|
| `GET /` | empty response, used as ping |
| `GET /list` | page shell with title and footer controls, loads the game list |
| `GET /list/events` | read-only game list, reloaded when the browser window gets the focus |
| `GET /list/edit` | editor for the games |
| `GET /list/edit/row` | empty row for a new manual game |
| `POST /list/edit` | saves the changes, requires the submit password |

- Games from the DBB schedule only allow changing the scouters and cannot be deleted. Manual
  games can be edited completely and deleted.
- The editor ([event_editor.js](scout_sync/app/web/event_editor.js)) sends only the changed
  fields and asks for confirmation before saving ten or more changes at once. All changes of
  a save are written in one transaction, so edits of different fields by two people at the
  same time are both kept.
- The footer switch shows how many games each scouter is assigned to, split into BBL/Eurocup,
  ProA and other leagues ([assignment_summary.js](scout_sync/app/web/assignment_summary.js)).
- The web page texts use the informal German "du".

## Configuration

The app reads [scout_sync/config/scout_sync.cfg](scout_sync/config/scout_sync.cfg) (the
`CONFIG_FILE` in [scout_sync/config/__init__.py](scout_sync/config/__init__.py)). Start from
[scout_sync.cfg.template](scout_sync/config/scout_sync.cfg.template). Empty values of the
secrets and of the database connection are read from environment variables.

| Section | Key | Meaning |
|---|---|---|
| `COMMON` | `log_file` | log file, empty: log to stderr |
| | `timezone` | timezone of the games, e.g. `Europe/Berlin` |
| | `port` | port of the development server |
| | `schedule_request_timeout` | timeout of DBB requests in seconds |
| | `calendar_backend` | `caldav` or `google` |
| | `secret_key` | key for the encrypted passwords (`SECRET_KEY`) |
| `GOOGLE_API` | `oauth_info`, `service_account_info` | Google credentials (`OAUTH_INFO`, `SERVICE_ACCOUNT_INFO`) |
| `CALENDAR` | `id` | Google calendar id |
| `DATABASE` | `host`, `port`, `user`, `password`, `name` | MariaDB connection (`DATABASE_HOST`, default `localhost`, `DATABASE_PORT`, default `3306`, `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_NAME`) |
| `SYNC_JOB` | `interval` | minutes between full syncs, no periodic sync without it |
| | `calendar_retry_interval` | minutes before a failed calendar update is repeated (default 5) |
| `SCAN_LEAGUES_JOB` | `interval` | minutes between league scans, no scan without it |

Everything that users change, from the page title to the scouters and leagues, is stored in
the database (see [Database management](#database-management)).

## Running the app

Install the dependencies (Python 3.10 or newer):

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
```

Start the development server on the configured port:

```bash
python -m scout_sync.app
```

The development server starts the scheduled syncs and league scans as well, so it changes
the configured database and calendar.

Production runs [Procfile](Procfile): gunicorn with one worker process and four threads. The
background scheduler runs inside the worker, so keep a single worker.

### Command line

| Command | Purpose |
|---|---|
| `python -m scout_sync.sync --from schedule` | full sync |
| `python -m scout_sync.sync --from database` | calendar-only sync (`--from cache` is an alias) |
| `python -m scout_sync.sync --init-database` | create the tables in an empty database |
| `python -m scout_sync.sync --set-password submit` | store the password for saving on the web page |
| `python -m scout_sync.sync --set-password caldav` | store the CalDAV password, encrypted |
| `python -m scout_sync.sync --refresh-credentials` | refresh the Google OAuth credentials |
| `python -m scout_sync.scan_leagues` | scan the DBB for new leagues of the teams |

### Tests and linting

```bash
python -m pytest
```

```bash
flake8 scout_sync tests
```

The tests need `pytest`, linting needs `flake8`. Neither touches the configured database,
calendar or the DBB API; only [tests/test_database.py](tests/test_database.py) uses a
database, and only the one given by the `TEST_DATABASE_*` variables.
