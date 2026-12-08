import contextlib
import copy

import pytest
from werkzeug.security import generate_password_hash

import scout_sync.app.app as app_module
from scout_sync.sync.sync import Event

SCOUTERS = [
    {'name': 'Alice', 'email': 'alice@example.com', 'active': True},
    {'name': 'Bob', 'email': 'bob@example.com', 'active': True}]
SUBMIT_PW_HASH = generate_password_hash('secret', method='pbkdf2:sha256:1000')


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, *args, **kwargs):
        self.jobs.append((args, kwargs))


class FakeDatabase:
    """In-memory stand-in for the MariaDB storage of DatabaseHandler"""

    def __init__(self):
        self.settings = {}
        self.scouters = copy.deepcopy(SCOUTERS)
        self.teams = []
        self.schedule_leagues = []
        self.arenas = {}
        self.events = {}
        self.invited = {}
        self.writes = []
        self.available = True

    def handler(self, check_schema=True):
        return FakeDatabaseHandler(self)

    def store_json(self, events, invited=False):
        self.handler().add_events([Event.from_json(e) for e in events], invited=invited)
        self.writes.clear()

    def json_events(self):
        return [self.events[event_id].as_json() for event_id in sorted(self.events)]


class FakeDatabaseHandler:
    def __init__(self, database):
        self._db = database

    def __enter__(self):
        if not self._db.available:
            raise OSError('database not available')

        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    @contextlib.contextmanager
    def transaction(self):
        state = ('settings', 'schedule_leagues', 'events', 'invited')
        snapshot = {name: copy.deepcopy(getattr(self._db, name)) for name in state}
        try:
            yield

        except BaseException:
            for name, value in snapshot.items():
                setattr(self._db, name, value)

            raise

    def lock_sync(self):
        return True

    def get_settings(self):
        return dict(self._db.settings)

    def set_setting(self, name, value):
        self._db.settings[name] = value

    def list_scouters(self):
        return sorted(copy.deepcopy(self._db.scouters), key=lambda s: s['name'])

    def list_teams(self):
        return copy.deepcopy(self._db.teams)

    def list_schedule_leagues(self):
        return copy.deepcopy(self._db.schedule_leagues)

    def add_schedule_leagues(self, leagues):
        teams = {team['id']: team for team in self._db.teams}
        for league in leagues:
            assert (league['league_id'], league['team_id']) not in {
                (stored['league_id'], stored['team_id'])
                for stored in self._db.schedule_leagues}
            self._db.schedule_leagues.append({
                **league,
                'id': len(self._db.schedule_leagues) + 1,
                'team_permanent_id': teams[league['team_id']]['team_permanent_id'],
                'team_season_id': None})

    def list_arenas(self):
        return dict(self._db.arenas)

    def list_events(self, for_update=False):
        return [copy.deepcopy(event) for event in self._db.events.values()]

    def _check_scouters(self, ev):
        unknown = set(ev.scouters or []) - {s['name'] for s in self._db.scouters}
        if unknown:
            raise ValueError(f'Unknown scouter for event {ev.id}: {unknown}')

    def add_events(self, events, invited=False):
        events = list(events)
        for ev in events:
            assert ev.id not in self._db.events
            self._check_scouters(ev)
            stored = copy.deepcopy(ev)
            stored.scouters = list(dict.fromkeys(ev.scouters or []))
            stored.declined_scouters = None
            self._db.events[ev.id] = stored
            self._db.invited[ev.id] = {scouter: invited for scouter in stored.scouters}

        if events:
            self._db.writes.append(('add', [ev.id for ev in events]))

    def update_events(self, events):
        events = list(events)
        for ev in events:
            self._check_scouters(ev)
            stored = copy.deepcopy(ev)
            stored.declined_scouters = None
            invited = self._db.invited[ev.id]
            if ev.scouters is None:
                stored.scouters = self._db.events[ev.id].scouters
            else:
                kept = [s for s in invited if s in ev.scouters]
                added = [s for s in dict.fromkeys(ev.scouters) if s not in invited]
                stored.scouters = kept + added
                self._db.invited[ev.id] = {
                    **{s: invited[s] for s in kept},
                    **{s: False for s in added}}

            self._db.events[ev.id] = stored

        if events:
            self._db.writes.append(('update', [ev.id for ev in events]))

    def delete_events(self, events):
        events = list(events)
        for ev in events:
            self._db.events.pop(ev.id)
            self._db.invited.pop(ev.id)

        if events:
            self._db.writes.append(('delete', [ev.id for ev in events]))

    def remove_declined_scouters(self, event_id, scouters):
        invited = self._db.invited[event_id]
        removed = [s for s in scouters if invited.get(s)]
        for scouter in removed:
            del invited[scouter]
            self._db.events[event_id].scouters.remove(scouter)

        return removed

    def set_invited_scouters(self, event_id, scouters):
        invited = self._db.invited[event_id]
        for scouter in invited:
            invited[scouter] = scouter in scouters


@pytest.fixture
def database():
    return FakeDatabase()


@pytest.fixture
def app_env(monkeypatch, database):
    original_scheduler = app_module._scheduler
    scheduler = FakeScheduler()
    database.settings.update({'title': 'Scouting Test', 'submit_pw': SUBMIT_PW_HASH})

    monkeypatch.setattr(Event, '_emails', {s['name']: s['email'] for s in SCOUTERS})
    monkeypatch.setattr(Event, '_names', {s['email']: s['name'] for s in SCOUTERS})
    monkeypatch.setattr(app_module, 'DatabaseHandler', database.handler)
    monkeypatch.setattr(app_module, '_scheduler', scheduler)
    monkeypatch.setitem(app_module._app.config, 'TESTING', True)

    try:
        yield {
            'database': database,
            'client': app_module._app.test_client(),
            'scheduler': scheduler}
    finally:
        app_module._scheduler = original_scheduler
