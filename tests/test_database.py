import os

import arrow
import pymysql
import pytest

from scout_sync.config import config
from scout_sync.sync.sync import DatabaseHandler, Event

TEST_DATABASE = {
    'host': os.getenv('TEST_DATABASE_HOST', 'localhost'),
    'port': int(os.getenv('TEST_DATABASE_PORT', '3306')),
    'user': os.getenv('TEST_DATABASE_USER', ''),
    'password': os.getenv('TEST_DATABASE_PASSWORD', ''),
    'name': os.getenv('TEST_DATABASE_NAME', '')}

pytestmark = pytest.mark.skipif(
    'test' not in TEST_DATABASE['name'],
    reason=(
        'MariaDB tests need TEST_DATABASE_NAME (containing "test") and '
        'TEST_DATABASE_HOST/_PORT/_USER/_PASSWORD'))


@pytest.fixture
def db(monkeypatch):
    for key, value in TEST_DATABASE.items():
        monkeypatch.setattr(
            type(config), f'database_{key}', property(lambda _, value=value: value))

    connection = pymysql.connect(
        host=TEST_DATABASE['host'],
        port=TEST_DATABASE['port'],
        user=TEST_DATABASE['user'],
        password=TEST_DATABASE['password'],
        database=TEST_DATABASE['name'])
    with connection.cursor() as cursor:
        cursor.execute('DROP TABLE IF EXISTS event_scouters, events, sync_state')

    connection.close()
    monkeypatch.setattr(DatabaseHandler, '_schema_created', False)

    with DatabaseHandler() as db_hdl:
        yield db_hdl


def invited_flags(db_hdl):
    with db_hdl._connection.cursor() as cursor:
        cursor.execute('SELECT event_id, scouter, invited FROM event_scouters ORDER BY id')
        return [(row['event_id'], row['scouter'], bool(row['invited'])) for row in cursor]


def dbb_event(**overrides):
    values = {
        'id': '2030_100_12',
        'datetime': arrow.get(2030, 9, 20, 16, 30, tzinfo=config.timezone),
        'location': 'Halle Süd',
        'league': 'BBL',
        'opponent': 'Gegner A',
        'scouters': ['Alice', 'Bob'],
        'schedule_info': {'match_id': '1012', 'league_id': '55802'}}
    values.update(overrides)
    return Event(**values)


def test_events_round_trip(db):
    winter = dbb_event(
        id='manual-winter',
        datetime=arrow.get(2030, 12, 20, 19, 0, tzinfo=config.timezone),
        location=None,
        opponent='x' * 1000,
        scouters=[],
        schedule_info=None)
    db.add_events([dbb_event(), winter])

    stored = {ev.id: ev for ev in db.list_events()}

    assert [ev.id for ev in db.list_events()] == ['2030_100_12', 'manual-winter']
    assert stored['2030_100_12'].as_json() == dbb_event().as_json()
    assert stored['manual-winter'].as_json() == winter.as_json()
    assert stored['2030_100_12'].datetime.format('HH:mm ZZ') == '16:30 +02:00'
    assert stored['manual-winter'].datetime.format('HH:mm ZZ') == '19:00 +01:00'


def test_add_events_sets_invited_flag(db):
    db.add_events([dbb_event()], invited=True)
    db.add_events([dbb_event(id='2030_100_13', scouters=['Alice', 'Alice'])])

    assert invited_flags(db) == [
        ('2030_100_12', 'Alice', True),
        ('2030_100_12', 'Bob', True),
        ('2030_100_13', 'Alice', False)]


def test_update_events_keeps_invited_flag_of_unchanged_scouters(db):
    db.add_events([dbb_event()], invited=True)

    db.update_events([dbb_event(opponent='Gegner B', scouters=['Carol', 'Bob'])])

    (stored,) = db.list_events()
    assert stored.opponent == 'Gegner B'
    assert stored.scouters == ['Bob', 'Carol']
    assert invited_flags(db) == [
        ('2030_100_12', 'Bob', True),
        ('2030_100_12', 'Carol', False)]


def test_update_events_without_scouters_keeps_scouters(db):
    db.add_events([dbb_event()], invited=True)

    db.update_events([dbb_event(location='Neue Halle', scouters=None, schedule_info={
        'match_id': '1012', 'league_id': '55803'})])

    (stored,) = db.list_events()
    assert stored.location == 'Neue Halle'
    assert stored.schedule_info == {'match_id': '1012', 'league_id': '55803'}
    assert stored.scouters == ['Alice', 'Bob']
    assert all(invited for _, _, invited in invited_flags(db))


def test_remove_declined_scouters_only_removes_invited_scouters(db):
    db.add_events([dbb_event(scouters=['Alice'])], invited=True)
    db.update_events([dbb_event(scouters=['Alice', 'Bob'])])

    removed = db.remove_declined_scouters('2030_100_12', ['Alice', 'Bob', 'Carol'])

    assert removed == ['Alice']
    assert db.list_events()[0].scouters == ['Bob']


def test_set_invited_scouters(db):
    db.add_events([dbb_event(scouters=['Alice', 'Bob'])])

    db.set_invited_scouters('2030_100_12', ['Bob', 'Carol'])
    assert invited_flags(db) == [
        ('2030_100_12', 'Alice', False),
        ('2030_100_12', 'Bob', True)]

    db.set_invited_scouters('2030_100_12', [])
    assert not any(invited for _, _, invited in invited_flags(db))


def test_delete_events_removes_scouters(db):
    db.add_events([dbb_event(), dbb_event(id='2030_100_13')])

    db.delete_events([dbb_event()])

    assert [ev.id for ev in db.list_events()] == ['2030_100_13']
    assert {event_id for event_id, _, _ in invited_flags(db)} == {'2030_100_13'}


def test_transaction_rolls_back_on_error(db):
    db.add_events([dbb_event(id='2030_100_13')])

    with pytest.raises(pymysql.err.IntegrityError):
        with db.transaction():
            assert len(db.list_events(for_update=True)) == 1
            db.add_events([dbb_event()])
            db.delete_events([dbb_event(id='2030_100_13')])
            db.add_events([dbb_event()])

    assert [ev.id for ev in db.list_events()] == ['2030_100_13']


def test_state_values(db):
    assert db.get_state('calendar_import') is None

    db.set_state('calendar_import', 'first')
    db.set_state('calendar_import', 'second')

    assert db.get_state('calendar_import') == 'second'


def test_sync_lock_is_exclusive_until_connection_closes(db, monkeypatch):
    monkeypatch.setattr(DatabaseHandler, '_SYNC_LOCK_TIMEOUT', 0)

    with DatabaseHandler() as first:
        assert first.lock_sync() is True
        with DatabaseHandler() as second:
            assert second.lock_sync() is False

    with DatabaseHandler() as third:
        assert third.lock_sync() is True
