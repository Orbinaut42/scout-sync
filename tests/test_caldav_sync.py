import copy
import json
import logging
import sys
from types import SimpleNamespace

import arrow
import pytest
import vobject
from cryptography.fernet import Fernet

from scout_sync.config import config
from scout_sync.sync.sync import CalDavHandler, Event

sync_module = sys.modules['scout_sync.sync.sync']


NAMES = {
    'Alice': 'alice@example.com',
    'Bob': 'bob@example.com'}
EMAILS = {email: name for name, email in NAMES.items()}
SECRET_KEY = Fernet.generate_key().decode()
CALDAV_SETTINGS = {
    'caldav_url': 'https://caldav.example.com',
    'caldav_calendar_name': 'Scouting',
    'caldav_username': 'scout@example.com',
    'caldav_password': Fernet(SECRET_KEY).encrypt(b'caldav-secret').decode()}


@pytest.fixture
def scouter_maps(monkeypatch):
    monkeypatch.setattr(Event, '_emails', NAMES.copy())
    monkeypatch.setattr(Event, '_names', EMAILS.copy())
    monkeypatch.setattr(type(config), 'secret_key', property(lambda _: SECRET_KEY))
    return NAMES


def caldav_handler(**overrides):
    settings = {**CALDAV_SETTINGS, **overrides}
    return CalDavHandler(
        url=settings['caldav_url'],
        calendar_name=settings['caldav_calendar_name'],
        username=settings['caldav_username'],
        password=settings['caldav_password'])


def future_event(**overrides):
    values = {
        'id': '55802_163079_12',
        'datetime': arrow.get(2030, 9, 20, 16, 30, tzinfo=config.timezone),
        'location': 'Arena',
        'league': 'BBL',
        'opponent': 'Opponent A',
        'scouters': ['Alice', 'Bob'],
        'schedule_info': {'match_id': 'match-1', 'league_id': 'league-1'}}
    values.update(overrides)
    return Event(**values)


def wrap_ical(vevent):
    calendar = vobject.iCalendar()
    calendar.add('prodid').value = '-//Scout Sync//'
    calendar.add('version').value = '2.0'
    calendar.add(vevent)
    return calendar


def attendees(vevent):
    return vevent.contents.get('attendee', [])


class FakeCalDavEvent:
    def __init__(self, calendar_vcal):
        self._vcal = calendar_vcal
        self._pending_vcal = None
        self.calendar = None
        self.deleted = False
        self.save_calls = []

    @property
    def id(self):
        uid_props = self._vcal.vevent.contents.get('uid')
        return None if not uid_props else str(uid_props[0].value)

    def get_vobject_instance(self):
        # deepcopy keeps missing properties (vobject's serialize invents a UID)
        return copy.deepcopy(self._vcal)

    @property
    def data(self):
        return self._vcal.serialize()

    @data.setter
    def data(self, value):
        if type(value).__module__.startswith('vobject'):
            self._pending_vcal = value
        else:
            self._pending_vcal = vobject.readOne(value)

    def save(self, increase_seqno=True):
        if self.calendar is not None and self.calendar.error is not None:
            raise self.calendar.error

        self._vcal = self._pending_vcal
        self.save_calls.append({'increase_seqno': increase_seqno})
        return self

    def delete(self):
        if self.calendar is not None and self.calendar.error is not None:
            raise self.calendar.error

        self.deleted = True
        if self.calendar is not None:
            self.calendar._resources.remove(self)


class FakeCalendar:
    def __init__(self, name='Scouting', resources=None):
        self.name = name
        self._resources = list(resources or [])
        for resource in self._resources:
            resource.calendar = self

        self.added = []
        self.client = None
        self.error = None

    def get_display_name(self):
        return self.name

    def get_events(self):
        return list(self._resources)

    def add_event(self, ical):
        if self.error is not None:
            raise self.error

        if type(ical).__module__.startswith('vobject'):
            calendar_vcal = ical
        else:
            calendar_vcal = vobject.readOne(ical)

        resource = FakeCalDavEvent(calendar_vcal)
        resource.calendar = self
        self.added.append(resource)
        self._resources.append(resource)
        return resource


class FakePrincipal:
    def __init__(self, calendars):
        self._calendars = calendars

    def get_calendars(self):
        return self._calendars


class FakeClient:
    def __init__(self, calendars, scheduling=True):
        self._principal = FakePrincipal(calendars)
        self._scheduling = scheduling

    def get_calendars(self, principal=None):
        if principal is not None:
            return principal.get_calendars()
        else:
            return self.get_principal().get_calendars()

    def get_principal(self):
        return self._principal

    def supports_scheduling(self):
        return self._scheduling


def connected_handler(monkeypatch, resources=None, scheduling=True):
    calendar = FakeCalendar(resources=resources)
    client = FakeClient([calendar], scheduling=scheduling)
    calendar.client = client
    monkeypatch.setattr(
        sync_module, 'get_calendar', lambda **kwargs: calendar)

    handler = caldav_handler()
    assert handler.connect() is True
    return handler, calendar


def test_as_vevent_from_vevent_round_trip(scouter_maps):
    original = future_event()

    round_tripped = Event.from_vevent(original.as_vevent(sequence=3, notify=True))

    assert round_tripped.id == original.id
    assert round_tripped.datetime == original.datetime
    assert round_tripped.location == original.location
    assert round_tripped.league == original.league
    assert round_tripped.opponent == original.opponent
    assert sorted(round_tripped.scouters) == sorted(original.scouters)
    assert round_tripped.schedule_info == original.schedule_info


def test_from_vevent_requires_uid(scouter_maps):
    vevent = future_event().as_vevent()
    del vevent.contents['uid']

    assert Event.from_vevent(vevent) is None


def test_as_vevent_omits_attendees_when_scouters_is_none(scouter_maps):
    vevent = future_event(scouters=None).as_vevent()

    assert 'attendee' not in vevent.contents


def test_as_vevent_empty_scouters_writes_no_attendees(scouter_maps):
    vevent = future_event(scouters=[]).as_vevent()

    assert 'attendee' not in vevent.contents


def test_as_vevent_notify_flag_sets_partstat_and_rsvp(scouter_maps):
    invited = future_event().as_vevent(notify=True)
    silent = future_event().as_vevent(notify=False)

    def parts(vevent):
        return {
            (str(a.params['CN'][0]),
             str(a.params['PARTSTAT'][0]).upper(),
             str(a.params['RSVP'][0]).upper())
            for a in attendees(vevent)}

    assert parts(invited) == {
        ('Alice', 'NEEDS-ACTION', 'TRUE'),
        ('Bob', 'NEEDS-ACTION', 'TRUE')}
    assert parts(silent) == {
        ('Alice', 'ACCEPTED', 'FALSE'),
        ('Bob', 'ACCEPTED', 'FALSE')}


def test_as_vevent_writes_sequence(scouter_maps):
    vevent = future_event().as_vevent(sequence=4)

    assert int(vevent.sequence.value) == 4


def test_as_vevent_sets_organizer(scouter_maps):
    vevent = future_event().as_vevent(organizer='scout@example.com')

    assert vevent.organizer.value == 'mailto:scout@example.com'
    assert 'organizer' not in future_event().as_vevent().contents


def test_set_scouters_matches_emails_case_insensitive(monkeypatch):
    monkeypatch.setattr(Event, '_emails', {})
    monkeypatch.setattr(Event, '_names', {})
    Event.set_scouters([
        {'name': 'Alice', 'email': 'Alice@Example.com', 'active': True},
        {'name': 'Guest', 'email': None, 'active': True}])
    vevent = future_event(scouters=['Alice']).as_vevent()
    attendees(vevent)[0].value = 'MAILTO:ALICE@example.COM'

    assert Event.from_vevent(vevent).scouters == ['Alice']


def test_scouter_without_email_gets_no_invitation_and_no_warning(scouter_maps, caplog):
    Event.set_scouters([
        {'name': 'Alice', 'email': 'alice@example.com', 'active': True},
        {'name': 'Guest', 'email': None, 'active': True}])

    with caplog.at_level(logging.WARNING):
        vevent = future_event(scouters=['Alice', 'Guest']).as_vevent()
        calendar_event = future_event(scouters=['Alice', 'Guest']).as_calendar_event()

    assert [str(a.params['CN'][0]) for a in attendees(vevent)] == ['Alice']
    assert [a['displayName'] for a in calendar_event['attendees']] == ['Alice']
    assert caplog.text == ''


def test_from_vevent_skips_declined_attendees(scouter_maps):
    vevent = future_event(scouters=['Alice']).as_vevent()
    attendees(vevent)[0].params['PARTSTAT'] = ['DECLINED']

    event = Event.from_vevent(vevent)

    assert event.scouters == []
    assert event.declined_scouters == ['Alice']


def test_from_calendar_event_collects_declined_attendees(scouter_maps):
    calendar_event = future_event().as_calendar_event()
    calendar_event['attendees'][0]['responseStatus'] = 'declined'
    calendar_event['attendees'][1]['responseStatus'] = 'accepted'

    event = Event.from_calendar_event(calendar_event)

    assert event.scouters == ['Bob']
    assert event.declined_scouters == ['Alice']


def test_from_vevent_handles_single_attendee(scouter_maps):
    vevent = future_event(scouters=['Bob']).as_vevent()

    event = Event.from_vevent(vevent)

    assert event.scouters == ['Bob']


def test_connect_fails_without_url(scouter_maps, monkeypatch, caplog):
    def fail(**kwargs):
        raise AssertionError('calendar must not be accessed')

    monkeypatch.setattr(sync_module, 'get_calendar', fail)
    handler = caldav_handler(caldav_url=None)

    with caplog.at_level(logging.ERROR):
        assert handler.connect() is False

    assert 'Connection to CalDAV calendar Scouting failed' in caplog.text


def test_connect_decrypts_password(scouter_maps, monkeypatch):
    requests = []

    def get_calendar(**kwargs):
        requests.append(kwargs)

    monkeypatch.setattr(sync_module, 'get_calendar', get_calendar)

    caldav_handler().connect()
    caldav_handler(caldav_password=None).connect()

    assert requests == [
        {
            'url': 'https://caldav.example.com',
            'username': 'scout@example.com',
            'password': 'caldav-secret',
            'calendar_name': 'Scouting'},
        {
            'url': 'https://caldav.example.com',
            'username': 'scout@example.com',
            'password': None,
            'calendar_name': 'Scouting'}]


def test_connect_fails_with_wrong_secret_key(scouter_maps, monkeypatch, caplog):
    monkeypatch.setattr(sync_module, 'get_calendar', lambda **kwargs: None)
    monkeypatch.setattr(
        type(config), 'secret_key', property(lambda _: Fernet.generate_key().decode()))
    handler = caldav_handler()

    with caplog.at_level(logging.ERROR):
        assert handler.connect() is False

    assert 'Connection to CalDAV calendar Scouting failed: InvalidToken' in caplog.text


def test_connect_fails_for_unknown_calendar(scouter_maps, monkeypatch, caplog):
    monkeypatch.setattr(sync_module, 'get_calendar', lambda **kwargs: None)
    handler = caldav_handler()

    with caplog.at_level(logging.ERROR):
        assert handler.connect() is False

    assert 'Connection to CalDAV calendar Scouting failed' in caplog.text


def test_connect_success_logs(scouter_maps, monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        handler, _ = connected_handler(monkeypatch)

    assert 'Connected to calendar: Scouting' in caplog.text


def test_list_events_when_disconnected_returns_none(scouter_maps):
    handler = caldav_handler()

    assert handler.list_events() is None


def test_mutators_when_disconnected_are_noops(scouter_maps):
    handler = caldav_handler()

    handler.add_events([future_event()])
    handler.update_events([future_event()])
    handler.delete_events([future_event()])


def test_list_events_builds_ids_and_skips_missing_uid(scouter_maps, monkeypatch):
    valid = FakeCalDavEvent(wrap_ical(future_event().as_vevent()))
    vevent = future_event(id='ignored').as_vevent()
    del vevent.contents['uid']
    invalid = FakeCalDavEvent(wrap_ical(vevent))

    handler, _ = connected_handler(monkeypatch, resources=[valid, invalid])
    events = handler.list_events()

    assert [e.id for e in events] == ['55802_163079_12']
    assert handler._resources['55802_163079_12'] is valid
    assert handler._resources[None] is invalid


def test_add_events_skips_missing_datetime_and_saves(scouter_maps, monkeypatch):
    handler, calendar = connected_handler(monkeypatch)
    handler.list_events()

    handler.add_events([
        future_event(id='manual-no-date', datetime=None),
        future_event(id='new-1')])

    assert len(calendar.added) == 1
    vevent = calendar.added[0].get_vobject_instance().vevent
    assert vevent.uid.value == 'new-1'
    assert 'new-1' in handler._resources


def test_update_events_increments_sequence(scouter_maps, monkeypatch):
    existing = FakeCalDavEvent(wrap_ical(future_event().as_vevent(sequence=2)))
    handler, _ = connected_handler(monkeypatch, resources=[existing])
    handler.list_events()

    handler.update_events([future_event(league='ProA')])

    assert existing.save_calls == [{'increase_seqno': False}]
    vevent = existing.get_vobject_instance().vevent
    assert int(vevent.sequence.value) == 3
    assert vevent.summary.value == 'Scouting ProA'


def test_update_events_omits_removed_attendee(scouter_maps, monkeypatch):
    existing = FakeCalDavEvent(wrap_ical(future_event().as_vevent(sequence=2)))
    handler, _ = connected_handler(monkeypatch, resources=[existing])
    handler.list_events()

    handler.update_events([future_event(scouters=['Alice'])])

    assert existing.save_calls == [{'increase_seqno': False}]
    vevent = existing.get_vobject_instance().vevent
    assert [str(a.value) for a in attendees(vevent)] == ['mailto:alice@example.com']


def test_update_events_missing_id_raises(scouter_maps, monkeypatch):
    handler, _ = connected_handler(monkeypatch)
    handler.list_events()

    with pytest.raises(ValueError, match='not in calendar'):
        handler.update_events([future_event(id='missing')])


def test_delete_events(scouter_maps, monkeypatch):
    existing = FakeCalDavEvent(wrap_ical(future_event().as_vevent()))
    handler, _ = connected_handler(monkeypatch, resources=[existing])
    handler.list_events()

    handler.delete_events([future_event()])

    assert existing.deleted is True


def test_delete_events_missing_id_raises(scouter_maps, monkeypatch):
    handler, _ = connected_handler(monkeypatch)
    handler.list_events()

    with pytest.raises(ValueError, match='not in calendar'):
        handler.delete_events([future_event(id='missing')])


def test_should_notify_only_future(scouter_maps):
    future = arrow.get(2030, 1, 1, tzinfo=config.timezone)
    past = arrow.get(2020, 1, 1, tzinfo=config.timezone)

    assert CalDavHandler._should_notify(future) is True
    assert CalDavHandler._should_notify(past) is False
    assert CalDavHandler._should_notify(past, future) is True
    assert CalDavHandler._should_notify(None, past) is False


def test_as_vevent_serializes_dtstart_with_configured_tzid(scouter_maps):
    calendar = wrap_ical(future_event().as_vevent())

    assert f'DTSTART;TZID={config.timezone}' in calendar.serialize()


def test_calendar_backend_property_values():
    from configparser import ConfigParser

    def backend_value(value=None):
        parser = ConfigParser()
        parser.add_section('COMMON')
        if value is not None:
            parser['COMMON']['calendar_backend'] = value

        class FakeConfig:
            _config_parser = parser

        return type(config).calendar_backend.fget(FakeConfig())

    assert backend_value('google') == 'google'
    assert backend_value('caldav') == 'caldav'
    assert backend_value(' CalDAV ') == 'caldav'
    assert backend_value() == 'caldav'

    with pytest.raises(ValueError, match='calendar_backend'):
        backend_value('outlook')


def test_connect_handles_connection_errors(scouter_maps, monkeypatch, caplog):
    def unreachable(**kwargs):
        raise OSError('name resolution failed')

    monkeypatch.setattr(sync_module, 'get_calendar', unreachable)
    handler = caldav_handler()

    with caplog.at_level(logging.ERROR):
        assert handler.connect() is False

    assert 'Connection to CalDAV calendar Scouting failed' in caplog.text
    assert handler.list_events() is None


def test_update_events_skips_rejected_event(scouter_maps, monkeypatch, caplog):
    def reject(*args, **kwargs):
        raise RuntimeError('412 precondition failed')

    first = FakeCalDavEvent(wrap_ical(future_event(id='first').as_vevent()))
    second = FakeCalDavEvent(wrap_ical(future_event(id='second').as_vevent()))
    handler, _ = connected_handler(monkeypatch, resources=[first, second])
    handler.list_events()
    first.save = reject

    with caplog.at_level(logging.ERROR):
        updated = handler.update_events([
            future_event(id='first', league='ProA'),
            future_event(id='second', league='ProA')])

    assert [ev.id for ev in updated] == ['second']
    assert 'Can not update event in calendar' in caplog.text
    assert first.get_vobject_instance().vevent.summary.value == 'Scouting BBL'
    assert second.get_vobject_instance().vevent.summary.value == 'Scouting ProA'
    assert handler.list_events() is not None
    assert handler.failed is True

    assert handler.connect() is True
    assert handler.failed is False


def test_connection_error_disconnects_handler(scouter_maps, monkeypatch, caplog):
    first = FakeCalDavEvent(wrap_ical(future_event(id='first').as_vevent()))
    second = FakeCalDavEvent(wrap_ical(future_event(id='second').as_vevent()))
    handler, calendar = connected_handler(monkeypatch, resources=[first, second])
    handler.list_events()
    calendar.error = OSError('connection timed out')

    with caplog.at_level(logging.ERROR):
        updated = handler.update_events([
            future_event(id='first', league='ProA'),
            future_event(id='second', league='ProA')])
        added = handler.add_events([future_event(id='third')])
        handler.delete_events([future_event(id='first')])

    assert updated == []
    assert added == []
    assert first.save_calls == [] and second.save_calls == []
    assert first.deleted is False
    assert caplog.text.count('Connection to CalDAV calendar Scouting lost') == 1
    assert handler.list_events() is None
    assert handler.failed is True


API_URL = 'https://www.basketball-bund.net/rest'
LEAGUE_ID = 55802
TEAM_ID = 163079


class FakeResponse:
    def __init__(self, data=None, status_code=200):
        self.status_code = status_code
        self.reason = 'OK' if status_code == 200 else 'Error'
        self._data = data

    def json(self):
        if self._data is None:
            raise json.decoder.JSONDecodeError('invalid', '', 0)

        return self._data


class FakeSession:
    def __init__(self, env):
        self._env = env

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def get(self, url, timeout=None):
        self._env.requested_urls.append(url)
        return self._env.responses.get(url, FakeResponse(status_code=404))


def dbb_match(match_no, opponent='Opponent A', **overrides):
    match = {
        'matchId': 1000 + match_no,
        'matchNo': match_no,
        'kickoffDate': '2030-09-20',
        'kickoffTime': '16:30',
        'ligaData': {'ligaId': LEAGUE_ID, 'seasonId': 2030, 'verbandId': 100},
        'abgesagt': False,
        'verzicht': False,
        'matchInfo': {'spielfeld': {'id': 1, 'bezeichnung': 'Arena'}},
        'guestTeam': {'teamname': opponent}}
    match.update(overrides)
    return match


def dbb_responses(matches, league_status=200):
    responses = {
        f'{API_URL}/competition/spielplan/id/{LEAGUE_ID}': FakeResponse(
            {'data': {'matches': [
                {
                    'matchId': match['matchId'],
                    'homeTeam': {'teamPermanentId': TEAM_ID, 'seasonTeamId': None}}
                for match in matches]}},
            status_code=league_status)}
    for match in matches:
        responses[f'{API_URL}/match/id/{match["matchId"]}/matchInfo'] = FakeResponse(
            {'data': match})

    return responses


def dbb_event(match_no, **overrides):
    values = {
        'id': f'2030_100_{match_no}',
        'datetime': arrow.get(2030, 9, 20, 16, 30, tzinfo=config.timezone),
        'location': 'Arena',
        'league': 'BBL',
        'opponent': 'Opponent A',
        'scouters': [],
        'schedule_info': {
            'match_id': str(1000 + match_no),
            'league_id': str(LEAGUE_ID),
            'schedule_league_id': 1}}
    values.update(overrides)
    return Event(**values)


def seed_calendar(calendar, events):
    resources = []
    for ev in events:
        resource = FakeCalDavEvent(wrap_ical(ev.as_vevent()))
        resource.calendar = calendar
        calendar._resources.append(resource)
        resources.append(resource)

    return resources


def calendar_events(calendar):
    events = [
        Event.from_vevent(resource.get_vobject_instance().vevent)
        for resource in calendar.get_events()]
    return {ev.id: ev for ev in events}


def decline(resource, email):
    for attendee in attendees(resource._vcal.vevent):
        if str(attendee.value) == f'mailto:{email}':
            attendee.params['PARTSTAT'] = ['DECLINED']


@pytest.fixture
def sync_env(monkeypatch, scouter_maps, database):
    calendar = FakeCalendar()
    calendar.client = FakeClient([calendar])
    env = SimpleNamespace(
        database=database,
        calendar=calendar,
        calendar_available=True,
        responses={},
        requested_urls=[])
    database.settings.update(CALDAV_SETTINGS)
    database.teams = [{'id': 1, 'name': 'BBL', 'team_permanent_id': TEAM_ID}]
    database.schedule_leagues = [{
        'id': 1,
        'name': 'BBL',
        'league_id': LEAGUE_ID,
        'team_id': 1,
        'team_permanent_id': TEAM_ID,
        'team_season_id': None,
        'required_scouters': 2}]

    monkeypatch.setattr(sync_module, 'DatabaseHandler', database.handler)
    monkeypatch.setattr(
        sync_module, 'get_calendar',
        lambda **kwargs: env.calendar if env.calendar_available else None)
    monkeypatch.setattr(sync_module.requests, 'Session', lambda: FakeSession(env))
    monkeypatch.setattr(
        type(config), 'calendar_backend', property(lambda _: 'caldav'))

    return env


def test_sync_rejects_unknown_source(sync_env):
    with pytest.raises(ValueError, match='Invalid value for source'):
        sync_module.sync('cache')


def test_sync_uses_scouters_and_calendar_settings_from_database(sync_env):
    sync_env.database.scouters = [
        {'name': 'Carol', 'email': 'carol@example.com', 'active': True}]
    sync_env.database.handler().add_events([
        future_event(id='manual-1', schedule_info=None, scouters=['Carol'])])

    assert sync_module.sync('database') is True

    (resource,) = sync_env.calendar.added
    vevent = resource.get_vobject_instance().vevent
    assert [str(a.value) for a in attendees(vevent)] == ['mailto:carol@example.com']
    assert vevent.organizer.value == 'mailto:scout@example.com'


def test_scouter_without_email_is_not_marked_invited(sync_env):
    sync_env.database.scouters.append({'name': 'Guest', 'email': None, 'active': True})
    sync_env.database.handler().add_events([
        future_event(id='manual-1', schedule_info=None, scouters=['Alice', 'Guest'])])

    assert sync_module.sync('database') is True

    assert sync_env.database.invited['manual-1'] == {'Alice': True, 'Guest': False}


def test_schedule_sync_without_leagues_skips_download_and_updates_calendar(
        sync_env, caplog):
    db = sync_env.database
    db.schedule_leagues = []
    db.handler().add_events([dbb_event(12, scouters=['Alice'])])

    with caplog.at_level(logging.WARNING):
        assert sync_module.sync('schedule') is True

    assert 'no schedule leagues in the database' in caplog.text
    assert sync_env.requested_urls == []
    assert set(db.events) == {'2030_100_12'}
    assert set(calendar_events(sync_env.calendar)) == {'2030_100_12'}


def test_schedule_sync_uses_league_name_and_arenas_from_database(sync_env):
    sync_env.database.schedule_leagues[0]['name'] = 'BBL Pokal'
    sync_env.database.arenas = {'1': 'Ratiopharm Arena'}
    sync_env.responses = dbb_responses([dbb_match(12)])

    sync_module.sync('schedule')

    stored = sync_env.database.events['2030_100_12']
    assert stored.league == 'BBL Pokal'
    assert stored.location == 'Ratiopharm Arena'
    assert stored.schedule_info == {
        'match_id': '1012', 'league_id': str(LEAGUE_ID), 'schedule_league_id': 1}


def test_schedule_sync_updates_database_and_calendar(sync_env):
    db = sync_env.database
    db.handler().add_events([
        dbb_event(12, scouters=['Alice']),
        dbb_event(13),
        dbb_event(15),
        future_event(id='manual-1', schedule_info=None, scouters=['Bob'])], invited=True)
    seed_calendar(sync_env.calendar, db.handler().list_events())
    sync_env.responses = dbb_responses([
        dbb_match(12, opponent='Opponent B'),
        dbb_match(14),
        dbb_match(15, abgesagt=True)])

    assert sync_module.sync('schedule') is True

    stored = {ev.id: ev for ev in db.handler().list_events()}
    assert set(stored) == {'2030_100_12', '2030_100_14', 'manual-1'}
    assert stored['2030_100_12'].opponent == 'Opponent B'
    assert stored['2030_100_12'].scouters == ['Alice']
    assert stored['2030_100_14'].scouters == []
    assert stored['manual-1'].scouters == ['Bob']

    in_calendar = calendar_events(sync_env.calendar)
    assert set(in_calendar) == set(stored)
    assert in_calendar['2030_100_12'].opponent == 'Opponent B'
    assert in_calendar['2030_100_12'].scouters == ['Alice']
    assert db.invited['2030_100_12'] == {'Alice': True}


def test_schedule_sync_keeps_events_of_failed_downloads(sync_env):
    db = sync_env.database
    db.handler().add_events([dbb_event(12, scouters=['Alice']), dbb_event(13)], invited=True)
    seed_calendar(sync_env.calendar, db.handler().list_events())

    sync_env.responses = dbb_responses([], league_status=500)
    sync_module.sync('schedule')

    assert set(db.events) == {'2030_100_12', '2030_100_13'}
    assert db.events['2030_100_12'].scouters == ['Alice']

    sync_env.responses = dbb_responses([dbb_match(12), dbb_match(13)])
    sync_env.responses[f'{API_URL}/match/id/1013/matchInfo'] = FakeResponse(status_code=500)
    sync_module.sync('schedule')

    assert set(db.events) == {'2030_100_12', '2030_100_13'}
    assert set(calendar_events(sync_env.calendar)) == {'2030_100_12', '2030_100_13'}


def test_schedule_sync_treats_missing_match_list_as_failed_download(sync_env, caplog):
    db = sync_env.database
    db.handler().add_events([dbb_event(12, scouters=['Alice'])], invited=True)
    seed_calendar(sync_env.calendar, db.handler().list_events())
    sync_env.responses = {
        f'{API_URL}/competition/spielplan/id/{LEAGUE_ID}': FakeResponse(
            {'data': {'matches': None}})}

    with caplog.at_level(logging.WARNING):
        assert sync_module.sync('schedule') is True

    assert set(db.events) == {'2030_100_12'}
    assert db.events['2030_100_12'].scouters == ['Alice']
    assert 'Can not read schedule for league BBL' in caplog.text


def test_sync_without_calendar_updates_database_and_catches_up_later(sync_env, caplog):
    db = sync_env.database
    sync_env.calendar_available = False
    sync_env.responses = dbb_responses([dbb_match(12)])

    with caplog.at_level(logging.WARNING):
        assert sync_module.sync('schedule') is False

    assert set(db.events) == {'2030_100_12'}
    assert 'calendar update is postponed' in caplog.text
    assert sync_env.calendar.added == []

    sync_env.calendar_available = True
    assert sync_module.sync('database') is True

    assert set(calendar_events(sync_env.calendar)) == {'2030_100_12'}


def test_declined_invitation_removes_scouter_from_database(sync_env, caplog):
    db = sync_env.database
    db.handler().add_events([dbb_event(12, scouters=['Alice', 'Bob'])], invited=True)
    (resource,) = seed_calendar(sync_env.calendar, db.handler().list_events())
    decline(resource, 'alice@example.com')

    with caplog.at_level(logging.INFO):
        sync_module.sync('database')

    assert db.events['2030_100_12'].scouters == ['Bob']
    assert db.invited['2030_100_12'] == {'Bob': True}
    assert 'Alice declined the invitation' in caplog.text
    assert resource.save_calls == []


def test_scouter_assigned_again_after_declining_is_invited_again(sync_env):
    db = sync_env.database
    db.handler().add_events([dbb_event(12, scouters=['Alice'])], invited=True)
    (resource,) = seed_calendar(sync_env.calendar, db.handler().list_events())
    decline(resource, 'alice@example.com')
    sync_module.sync('database')
    assert db.events['2030_100_12'].scouters == []

    reassigned = db.handler().list_events()[0]
    reassigned.scouters = ['Alice']
    db.handler().update_events([reassigned])
    sync_module.sync('database')

    assert db.events['2030_100_12'].scouters == ['Alice']
    assert db.invited['2030_100_12'] == {'Alice': True}
    assert [
        (str(a.value), a.params['PARTSTAT'][0])
        for a in attendees(resource.get_vobject_instance().vevent)] == [
        ('mailto:alice@example.com', 'NEEDS-ACTION')]


def test_failed_calendar_update_is_retried_with_next_sync(sync_env, caplog):
    db = sync_env.database
    db.handler().add_events([dbb_event(12), dbb_event(13)], invited=True)
    resources = seed_calendar(sync_env.calendar, db.handler().list_events())
    assigned = db.handler().list_events()
    for ev in assigned:
        ev.scouters = ['Alice']
    db.handler().update_events(assigned)
    sync_env.calendar.error = OSError('connection timed out')

    with caplog.at_level(logging.ERROR):
        assert sync_module.sync('database') is False

    assert 'Connection to CalDAV calendar Scouting lost' in caplog.text
    assert all(r.save_calls == [] for r in resources)
    assert db.invited == {
        '2030_100_12': {'Alice': False},
        '2030_100_13': {'Alice': False}}

    sync_env.calendar.error = None
    assert sync_module.sync('database') is True

    assert all(len(r.save_calls) == 1 for r in resources)
    assert db.invited == {
        '2030_100_12': {'Alice': True},
        '2030_100_13': {'Alice': True}}
    assert {
        ev_id: ev.scouters
        for ev_id, ev in calendar_events(sync_env.calendar).items()} == {
        '2030_100_12': ['Alice'],
        '2030_100_13': ['Alice']}


def test_sync_reports_rejected_calendar_update(sync_env):
    def reject(*args, **kwargs):
        raise RuntimeError('412 precondition failed')

    db = sync_env.database
    db.handler().add_events([dbb_event(12), dbb_event(13)])
    resources = seed_calendar(sync_env.calendar, db.handler().list_events())
    resources[0].save = reject
    assigned = db.handler().list_events()
    for ev in assigned:
        ev.scouters = ['Alice']
    db.handler().update_events(assigned)

    assert sync_module.sync('database') is False

    assert resources[1].save_calls != []
    assert db.invited == {
        '2030_100_12': {'Alice': False},
        '2030_100_13': {'Alice': True}}


def test_google_handler_sets_failed_for_rejected_event(scouter_maps):
    class FakeRequest:
        def execute(self):
            raise RuntimeError('403 forbidden')

    class FakeEvents:
        def insert(self, **kwargs):
            return FakeRequest()

    class FakeService:
        def events(self):
            return FakeEvents()

    handler = sync_module.CalendarHandler('calendar-id')
    handler._service = FakeService()

    assert handler.add_events([future_event()]) == []
    assert handler.failed is True


def test_google_calendar_lists_all_result_pages(scouter_maps):
    pages = {
        None: {
            'items': [{**future_event(id='first', scouters=[]).as_calendar_event(), 'id': 'g1'}],
            'nextPageToken': 'p2'},
        'p2': {
            'items': [{**future_event(id='second', scouters=[]).as_calendar_event(), 'id': 'g2'}]}}
    requests = []

    class FakeRequest:
        def __init__(self, page_token):
            self._page_token = page_token

        def execute(self):
            return pages[self._page_token]

    class FakeEvents:
        def list(self, **kwargs):
            requests.append(kwargs['pageToken'])
            return FakeRequest(kwargs['pageToken'])

    class FakeService:
        def events(self):
            return FakeEvents()

    handler = sync_module.CalendarHandler('calendar-id')
    handler._service = FakeService()

    assert [ev.id for ev in handler.list_events()] == ['first', 'second']
    assert handler._ids == {'first': 'g1', 'second': 'g2'}
    assert requests == [None, 'p2']
