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
def empty_db(monkeypatch):
    """Configure the test database and drop all its tables"""
    for key, value in TEST_DATABASE.items():
        monkeypatch.setattr(
            type(config), f'database_{key}', property(lambda _, value=value: value))

    monkeypatch.setattr(DatabaseHandler, '_schema_checked', False)
    connection = pymysql.connect(
        host=TEST_DATABASE['host'],
        port=TEST_DATABASE['port'],
        user=TEST_DATABASE['user'],
        password=TEST_DATABASE['password'],
        database=TEST_DATABASE['name'])
    with connection.cursor() as cursor:
        cursor.execute('SET FOREIGN_KEY_CHECKS = 0')
        cursor.execute('SHOW TABLES')
        for (table,) in cursor.fetchall():
            cursor.execute(f'DROP TABLE `{table}`')

    connection.close()


@pytest.fixture
def db(empty_db):
    with DatabaseHandler(check_schema=False) as db_hdl:
        db_hdl.init_schema()

    with DatabaseHandler() as db_hdl:
        execute(
            db_hdl,
            "INSERT INTO scouters (name, email) VALUES "
            "('Alice', 'alice@example.com'), ('Bob', 'bob@example.com'), ('Carol', NULL)")
        yield db_hdl


def execute(db_hdl, statement, args=None):
    with db_hdl._connection.cursor() as cursor:
        cursor.execute(statement, args)
        return cursor.fetchall()


def invited_flags(db_hdl):
    return [
        (row['event_id'], row['name'], bool(row['invited']))
        for row in execute(
            db_hdl,
            'SELECT s.event_id, c.name, s.invited FROM event_scouters s '
            'JOIN scouters c ON c.id = s.scouter_id ORDER BY s.id')]


def add_league(db_hdl):
    execute(db_hdl, "INSERT INTO teams (name, team_permanent_id) VALUES ('BBL', 163079)")
    db_hdl.add_schedule_leagues([
        {'name': 'BBL', 'league_id': 55802, 'team_id': 1, 'required_scouters': 2}])


def dbb_event(**overrides):
    values = {
        'id': '2030_100_12',
        'datetime': arrow.get(2030, 9, 20, 16, 30, tzinfo=config.timezone),
        'location': 'Halle Süd',
        'league': 'BBL',
        'opponent': 'Gegner A',
        'scouters': ['Alice', 'Bob'],
        'schedule_info': {'match_id': '1012', 'league_id': '55802', 'schedule_league_id': None}}
    values.update(overrides)
    return Event(**values)


def test_init_schema_creates_tables_and_settings(db):
    assert {row[f'Tables_in_{config.database_name}'] for row in execute(db, 'SHOW TABLES')} == {
        'settings', 'scouters', 'teams', 'schedule_leagues', 'arenas', 'events',
        'event_scouters'}
    assert db.get_settings() == {'schema_version': '1', 'title': 'Scouting', 'scan_token': '0'}

    with pytest.raises(RuntimeError, match='already contains tables'):
        db.init_schema()


def test_uninitialised_database_is_refused(empty_db):
    with pytest.raises(RuntimeError, match='not initialised.*--init-database'):
        with DatabaseHandler():
            pass


def test_schema_version_mismatch_is_refused(db, monkeypatch):
    db.set_setting('schema_version', '0')
    monkeypatch.setattr(DatabaseHandler, '_schema_checked', False)

    with pytest.raises(RuntimeError, match='schema version 0, expected version 1'):
        with DatabaseHandler():
            pass


def test_settings(db):
    db.set_setting('title', 'Scouting 2026/27')
    db.set_setting('submit_pw', 'hash')

    assert db.get_settings() == {
        'schema_version': '1',
        'title': 'Scouting 2026/27',
        'scan_token': '0',
        'submit_pw': 'hash'}


def test_scouters(db):
    execute(db, "UPDATE scouters SET active = FALSE WHERE name = 'Bob'")

    assert db.list_scouters() == [
        {'name': 'Alice', 'email': 'alice@example.com', 'active': True},
        {'name': 'Bob', 'email': 'bob@example.com', 'active': False},
        {'name': 'Carol', 'email': None, 'active': True}]

    with pytest.raises(pymysql.err.MySQLError):
        execute(db, "INSERT INTO scouters (name, email) VALUES ('Dave', 'Dave@example.com')")

    with pytest.raises(pymysql.err.IntegrityError):
        execute(db, "INSERT INTO scouters (name, email) VALUES ('Dave', 'bob@example.com')")

    execute(db, "INSERT INTO scouters (name) VALUES ('Dave')")
    assert [s['email'] for s in db.list_scouters()] == [
        'alice@example.com', 'bob@example.com', None, None]


def test_teams_leagues_and_arenas(db):
    execute(
        db,
        "INSERT INTO teams (name, team_permanent_id, verband_ids, akg_geschlecht_ids, "
        "default_required_scouters) VALUES ('NBBL Ulm', 163292, '[100]', '[\"2_1\"]', 1)")
    execute(db, "INSERT INTO teams (name) VALUES ('Season Team')")
    execute(db, "INSERT INTO arenas (id, name) VALUES (106934, 'Arena')")

    db.add_schedule_leagues([
        {'name': 'NBBL Ulm', 'league_id': 56103, 'team_id': 1, 'required_scouters': 1},
        {'name': 'NBBL Pokal', 'league_id': 56703, 'team_id': 1, 'required_scouters': None}])

    assert db.list_teams() == [
        {
            'id': 1, 'name': 'NBBL Ulm', 'team_permanent_id': 163292,
            'default_required_scouters': 1, 'verband_ids': [100], 'ligatyp_ids': [],
            'akg_geschlecht_ids': ['2_1'], 'altersklasse_ids': [], 'spielklasse_ids': []},
        {
            'id': 2, 'name': 'Season Team', 'team_permanent_id': None,
            'default_required_scouters': None, 'verband_ids': [], 'ligatyp_ids': [],
            'akg_geschlecht_ids': [], 'altersklasse_ids': [], 'spielklasse_ids': []}]
    assert db.list_schedule_leagues() == [
        {
            'id': 1, 'name': 'NBBL Ulm', 'league_id': 56103, 'team_id': 1,
            'team_permanent_id': 163292, 'team_season_id': None, 'required_scouters': 1},
        {
            'id': 2, 'name': 'NBBL Pokal', 'league_id': 56703, 'team_id': 1,
            'team_permanent_id': 163292, 'team_season_id': None, 'required_scouters': None}]
    assert db.list_arenas() == {'106934': 'Arena'}

    with pytest.raises(pymysql.err.IntegrityError):
        db.add_schedule_leagues([
            {'name': 'Duplicate', 'league_id': 56103, 'team_id': 1, 'required_scouters': None}])

    with pytest.raises(pymysql.err.MySQLError):
        execute(db, "UPDATE teams SET verband_ids = 'no json' WHERE id = 2")


def test_events_round_trip(db):
    add_league(db)
    scheduled = dbb_event(schedule_info={
        'match_id': '1012', 'league_id': '55802', 'schedule_league_id': 1})
    winter = dbb_event(
        id='manual-winter',
        datetime=arrow.get(2030, 12, 20, 19, 0, tzinfo=config.timezone),
        location=None,
        opponent='x' * 1000,
        scouters=['Carol'],
        schedule_info=None)
    db.add_events([scheduled, winter])

    stored = {ev.id: ev for ev in db.list_events()}

    assert [ev.id for ev in db.list_events()] == ['2030_100_12', 'manual-winter']
    assert stored['2030_100_12'].as_json() == scheduled.as_json()
    assert stored['manual-winter'].as_json() == winter.as_json()
    assert stored['2030_100_12'].datetime.format('HH:mm ZZ') == '16:30 +02:00'
    assert stored['manual-winter'].datetime.format('HH:mm ZZ') == '19:00 +01:00'

    execute(db, 'DELETE FROM schedule_leagues')
    assert db.list_events()[0].schedule_info == {
        'match_id': '1012', 'league_id': '55802', 'schedule_league_id': None}


def test_unknown_scouter_is_rejected(db):
    with pytest.raises(ValueError, match='Unknown scouter for event 2030_100_12: Dave'):
        with db.transaction():
            db.add_events([dbb_event(scouters=['Alice', 'Dave'])])

    assert db.list_events() == []

    db.add_events([dbb_event()])
    with pytest.raises(ValueError, match='Unknown scouter'):
        db.update_events([dbb_event(scouters=['Dave'])])


def test_scouter_with_assignments_cannot_be_deleted(db):
    db.add_events([dbb_event(scouters=['Alice'])])

    with pytest.raises(pymysql.err.IntegrityError):
        execute(db, "DELETE FROM scouters WHERE name = 'Alice'")

    execute(db, "DELETE FROM scouters WHERE name = 'Bob'")
    assert [s['name'] for s in db.list_scouters()] == ['Alice', 'Carol']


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
    add_league(db)
    db.add_events([dbb_event()], invited=True)

    db.update_events([dbb_event(location='Neue Halle', scouters=None, schedule_info={
        'match_id': '1012', 'league_id': '55803', 'schedule_league_id': 1})])

    (stored,) = db.list_events()
    assert stored.location == 'Neue Halle'
    assert stored.schedule_info == {
        'match_id': '1012', 'league_id': '55803', 'schedule_league_id': 1}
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


def test_sync_lock_is_exclusive_until_connection_closes(db, monkeypatch):
    monkeypatch.setattr(DatabaseHandler, '_SYNC_LOCK_TIMEOUT', 0)

    with DatabaseHandler() as first:
        assert first.lock_sync() is True
        with DatabaseHandler() as second:
            assert second.lock_sync() is False

    with DatabaseHandler() as third:
        assert third.lock_sync() is True
