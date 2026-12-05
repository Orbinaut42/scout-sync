import json
import logging
from pathlib import Path

import requests
from jsonschema import ValidationError, validate

from scout_sync.config import config
from scout_sync.sync import DatabaseHandler


logger = logging.getLogger(__name__)


def _load_json(filename):
    path = Path(__file__).with_name(filename)
    with path.open(encoding='utf-8') as file:
        return json.load(file)


liga_list_schema = _load_json('liga_list_schema.json')
liga_schedule_schema = _load_json('liga_schedule_schema.json')

api_url = 'https://www.basketball-bund.net/rest'
list_url = f"{api_url}/wam/liga/list?startAtIndex={{start_idx}}"
schedule_url = f"{api_url}/competition/spielplan/id/{{league_id}}"


def _fetch_leagues(session, params):
    leagues = []
    start_idx = 0

    while True:
        url = list_url.format(start_idx=start_idx)
        response = session.post(
            url, json=params, timeout=config.schedule_request_timeout)

        if response.status_code != 200:
            logger.error('Error: %s - %s', response.status_code, response.text)
            break

        response_content = response.json()
        try:
            validate(instance=response_content, schema=liga_list_schema)
        except ValidationError as error:
            logger.error('Invalid response JSON: %s', error.message)
            break

        response_data = response_content['data']
        leagues.extend(response_data['ligen'])

        if not response_data['hasMoreData']:
            break

        start_idx += response_data['size']

    return leagues


def _find_team_leagues(session, params, team_permanent_id):
    league_ids = []

    for league in _fetch_leagues(session, params):
        league_id = league['ligaId']
        url = schedule_url.format(league_id=league_id)
        response = session.get(url, timeout=config.schedule_request_timeout)

        if response.status_code != 200:
            logger.error(
                'Error fetching schedule for league %s: %s - %s',
                league_id, response.status_code, response.text)
            continue

        response_data = response.json()
        try:
            validate(instance=response_data, schema=liga_schedule_schema)
        except ValidationError as error:
            logger.error(
                'Invalid schedule JSON for league %s: %s',
                league_id, error.message)
            continue

        home_team_ids = [
            match['homeTeam']['teamPermanentId']
            for match in response_data['data']['matches']]

        if team_permanent_id in home_team_ids:
            league_ids.append(league_id)

    return league_ids


def update_schedule_leagues():
    """Scan the DBB league list for leagues with home games of the teams in the database
    and add the leagues that are not stored yet to the schedule leagues"""

    with DatabaseHandler() as db_hdl:
        token = db_hdl.get_settings().get('scan_token', '0')
        teams = db_hdl.list_teams()
        known_leagues = {
            (league['league_id'], league['team_id'])
            for league in db_hdl.list_schedule_leagues()}

    try:
        token = json.loads(token)
    except json.JSONDecodeError:
        pass

    new_leagues = []
    with requests.Session() as session:
        for team in teams:
            if team['team_permanent_id'] is None:
                continue

            params = {
                'token': token,
                'verbandIds': team['verband_ids'],
                'ligatypIds': team['ligatyp_ids'],
                'akgGeschlechtIds': team['akg_geschlecht_ids'],
                'altersklasseIds': team['altersklasse_ids'],
                'spielklasseIds': team['spielklasse_ids']}
            league_ids = _find_team_leagues(session, params, team['team_permanent_id'])
            logger.debug(
                'Leagues for %s (%s): %s',
                team['name'], team['team_permanent_id'], league_ids)

            for league_id in league_ids:
                if (league_id, team['id']) in known_leagues:
                    continue

                known_leagues.add((league_id, team['id']))
                new_leagues.append({
                    'name': team['name'],
                    'league_id': league_id,
                    'team_id': team['id'],
                    'required_scouters': team['default_required_scouters']})

    if new_leagues:
        with DatabaseHandler() as db_hdl, db_hdl.transaction():
            db_hdl.add_schedule_leagues(new_leagues)
