import pytest

import scout_sync.scan_leagues as scan_leagues


def team(team_id, name, team_permanent_id, **overrides):
    values = {
        'id': team_id,
        'name': name,
        'team_permanent_id': team_permanent_id,
        'verband_ids': [100],
        'ligatyp_ids': [],
        'akg_geschlecht_ids': ['2_1'],
        'altersklasse_ids': [],
        'spielklasse_ids': [3],
        'default_required_scouters': 2}
    values.update(overrides)
    return values


@pytest.fixture
def scan_env(monkeypatch, database):
    database.settings['scan_token'] = '0'
    database.teams = [team(1, 'BBL', 163079), team(2, 'NBBL Ulm', 163292)]
    database.schedule_leagues = [{
        'id': 1,
        'name': 'BBL',
        'league_id': 55802,
        'team_id': 1,
        'team_permanent_id': 163079,
        'team_season_id': None,
        'required_scouters': 2}]
    found_leagues = {163079: [55802, 55803], 163292: [56103, 56103]}
    requests = []

    def find_team_leagues(session, params, team_permanent_id):
        requests.append((params, team_permanent_id))
        return found_leagues.get(team_permanent_id, [])

    monkeypatch.setattr(scan_leagues, 'DatabaseHandler', database.handler)
    monkeypatch.setattr(scan_leagues, '_find_team_leagues', find_team_leagues)
    return {'database': database, 'requests': requests}


def test_update_schedule_leagues_sends_team_parameters(scan_env):
    scan_leagues.update_schedule_leagues()

    assert scan_env['requests'][0] == (
        {
            'token': 0,
            'verbandIds': [100],
            'ligatypIds': [],
            'akgGeschlechtIds': ['2_1'],
            'altersklasseIds': [],
            'spielklasseIds': [3]},
        163079)
    assert [team_permanent_id for _, team_permanent_id in scan_env['requests']] == [
        163079, 163292]


def test_update_schedule_leagues_adds_only_new_leagues(scan_env):
    scan_leagues.update_schedule_leagues()

    assert [
        (league['name'], league['league_id'], league['team_id'], league['required_scouters'])
        for league in scan_env['database'].schedule_leagues] == [
        ('BBL', 55802, 1, 2),
        ('BBL', 55803, 1, 2),
        ('NBBL Ulm', 56103, 2, 2)]


def test_update_schedule_leagues_keeps_text_token_and_skips_teams_without_id(scan_env):
    scan_env['database'].settings['scan_token'] = 'abc'
    scan_env['database'].teams.append(team(3, 'Season Team', None))

    scan_leagues.update_schedule_leagues()

    assert [params['token'] for params, _ in scan_env['requests']] == ['abc', 'abc']
    assert [team_permanent_id for _, team_permanent_id in scan_env['requests']] == [
        163079, 163292]


def test_update_schedule_leagues_without_new_leagues_writes_nothing(scan_env, monkeypatch):
    monkeypatch.setattr(
        scan_leagues, '_find_team_leagues', lambda session, params, team_id: [])
    stored = list(scan_env['database'].schedule_leagues)

    scan_leagues.update_schedule_leagues()

    assert scan_env['database'].schedule_leagues == stored
