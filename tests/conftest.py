import contextlib
import copy

import pytest

import scout_sync.app.app as app_module
from scout_sync.config import config
from scout_sync.sync.sync import Event


class FakeScheduler:
    def __init__(self):
        self.jobs = []

    def add_job(self, *args, **kwargs):
        self.jobs.append((args, kwargs))


class FakeDatabase:
    """In-memory stand-in for the MariaDB storage of DatabaseHandler"""

    def __init__(self):
        self.events = {}
        self.invited = {}
        self.state = {}
        self.writes = []
        self.available = True

    def handler(self):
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
        snapshot = copy.deepcopy((self._db.events, self._db.invited, self._db.state))
        try:
            yield

        except BaseException:
            self._db.events, self._db.invited, self._db.state = snapshot
            raise

    def lock_sync(self):
        return True

    def get_state(self, name):
        return self._db.state.get(name)

    def set_state(self, name, value):
        self._db.state[name] = value

    def list_events(self, for_update=False):
        return [copy.deepcopy(event) for event in self._db.events.values()]

    def add_events(self, events, invited=False):
        events = list(events)
        for ev in events:
            assert ev.id not in self._db.events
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
    names = {
        'Alice': 'alice@example.com',
        'Bob': 'bob@example.com'}
    scheduler = FakeScheduler()

    monkeypatch.setattr(
        type(config), 'emails', property(lambda _: names.copy()))
    monkeypatch.setattr(
        type(config), 'submit_pw', property(lambda _: 'secret'))
    monkeypatch.setattr(Event, '_emails', names.copy())
    monkeypatch.setattr(
        Event,
        '_names',
        {email: name for name, email in names.items()})
    monkeypatch.setattr(app_module, 'DatabaseHandler', database.handler)
    monkeypatch.setattr(app_module, '_scheduler', scheduler)
    monkeypatch.setitem(app_module._app.config, 'TESTING', True)

    try:
        yield {
            'database': database,
            'client': app_module._app.test_client(),
            'names': names,
            'scheduler': scheduler}
    finally:
        app_module._scheduler = original_scheduler
