import logging
import contextlib
import datetime
import os
import re
import requests
import arrow
import json
import time
import vobject
import pymysql
from pymysql.cursors import DictCursor
from cryptography.fernet import Fernet
from .google_api import GoogleCalendarAPI
from caldav.davclient import get_calendar  # get_davclient
from ..config import config

logging.basicConfig(
    filename=config.log_file,
    format='%(asctime)s %(levelname)s: %(message)s',
    datefmt='%Y-%m-%dT%H:%M:%S',
    level=logging.INFO)

logging.getLogger('googleapiclient').setLevel(logging.ERROR)


class Event:
    """Manages conversion between different event representation
    formats (DBB schedule, Google Calendar, CalDAV, JSON)
    declined_scouters holds the scouters who declined the invitation in the calendar
    The scouter names and emails are set with set_scouters."""

    _emails = {}
    _names = {}

    def __init__(
            self, id, datetime,
            location=None,
            league=None,
            opponent=None,
            scouters=None,
            schedule_info=None,
            declined_scouters=None):
        self.id = str(id)
        self.datetime = datetime
        self.location = location
        self.league = league
        self.opponent = opponent
        self.scouters = scouters
        self.schedule_info = schedule_info
        self.declined_scouters = declined_scouters

    @classmethod
    def set_scouters(cls, scouters):
        """Set the scouters (dicts with name and email, which may be None) used to
        convert between scouter names and calendar attendees"""
        cls._emails = {s['name']: s['email'] for s in scouters}
        cls._names = {s['email'].lower(): s['name'] for s in scouters if s['email']}

    @classmethod
    def from_calendar_event(cls, event):
        """Create an event from a Google Calendar event"""

        event_extended_properties = event.get('extendedProperties', {}).get('private', {})
        event_id = event_extended_properties.get('matchNo')
        if event_id is None:
            logging.warning(
                f"Invalid event at {event['start'].get('dateTime') or event['start'].get('date')}")
            return

        schedule_info = {
                'match_id': event_extended_properties.get('matchId'),
                'league_id': event_extended_properties.get('leagueId')}
        if schedule_info['match_id'] is None or schedule_info['league_id'] is None:
            schedule_info = None

        scouter_list = []
        declined_list = []
        for a in event.get('attendees', []):
            if a['responseStatus'] == 'declined':
                if a['email'].lower() in cls._names:
                    declined_list.append(cls._names[a['email'].lower()])

                continue

            try:
                scouter_list.append(cls._names[a['email'].lower()])
            except KeyError:
                logging.warning(
                    f"Unknown email in calendar event at {event['start'].get('dateTime') or event['start'].get('date')}: {a['email']}")  # noqa: E501

        e = cls(
            id=event_id,
            datetime=arrow.get(event['start'].get('dateTime') or event['start'].get('date')),
            location=event.get('location', None),
            league=event.get('summary', '').replace('Scouting ', '') or None,
            opponent=event.get('description', None),
            scouters=scouter_list,
            schedule_info=schedule_info,
            declined_scouters=declined_list)

        return e

    @classmethod
    def from_vevent(cls, event):
        """Create an event from a vobject VEVENT component"""

        uid_props = event.contents.get('uid')
        dtstart_props = event.contents.get('dtstart')
        dt = dtstart_props[0].value if dtstart_props else None
        if not uid_props:
            logging.warning(
                f"Invalid event at {dt if dt else 'unknown time'}")
            return
        uid = uid_props[0].value

        x_match = event.contents.get('x-match-id')
        x_league = event.contents.get('x-league-id')
        schedule_info = {
                'match_id': x_match[0].value if x_match else None,
                'league_id': x_league[0].value if x_league else None}
        if schedule_info['match_id'] is None or schedule_info['league_id'] is None:
            schedule_info = None
        else:
            schedule_info = {
                'match_id': str(schedule_info['match_id']),
                'league_id': str(schedule_info['league_id'])}

        scouter_list = []
        declined_list = []
        for a in event.contents.get('attendee', []):
            email = str(a.value)
            if email.lower().startswith('mailto:'):
                email = email[7:]

            partstat_vals = a.params.get('PARTSTAT') or []
            partstat = str(partstat_vals[0] if partstat_vals else '').upper()
            if partstat == 'DECLINED':
                if email.lower() in cls._names:
                    declined_list.append(cls._names[email.lower()])

                continue

            try:
                scouter_list.append(cls._names[email.lower()])
            except KeyError:
                logging.warning(
                    f"Unknown email in calendar event at {dt}: {email}")

        if isinstance(dt, datetime.datetime):
            if dt.tzinfo is None:
                event_datetime = arrow.Arrow.fromdatetime(dt, tzinfo=config.timezone)
            else:
                event_datetime = arrow.get(dt)
        elif dt is not None:
            event_datetime = arrow.Arrow.fromdatetime(
                datetime.datetime.combine(dt, datetime.time()), tzinfo=config.timezone)
        else:
            event_datetime = None

        def text(prop):
            props = event.contents.get(prop)
            return None if not props else str(props[0].value)

        league = text('summary') or ''
        e = cls(
            id=str(uid),
            datetime=event_datetime,
            location=text('location'),
            league=league.replace('Scouting ', '') or None,
            opponent=text('description'),
            scouters=scouter_list,
            schedule_info=schedule_info,
            declined_scouters=declined_list)

        return e

    @classmethod
    def from_DBB_schedule(cls, event, league, arenas):
        """Create an event from a JSON object (DBB schedule)
        league -> dict schedule league (name and id) the event was downloaded for
        arenas -> dict arena names by DBB arena id (as string)"""
        try:
            datetime = arrow.get(
                f"{event['kickoffDate']}T{event['kickoffTime']}",
                tzinfo=config.timezone)
        except Exception:
            datetime = arrow.get(2147483648, tzinfo=config.timezone)

        try:
            location_id = event['matchInfo']['spielfeld']['id']
            location = arenas.get(str(location_id))
            if location is None:
                logging.info(f"Event at {datetime}: Unknown arena ID in Schedule: {location_id}")
                location = event['matchInfo']['spielfeld']['bezeichnung']
        except Exception:
            location = None

        try:
            opponent = event['guestTeam']['teamname']
        except Exception:
            opponent = None

        e = cls(
            id=f"{event['ligaData']['seasonId']}_{event['ligaData']['verbandId']}_{event['matchNo']}",  # noqa: E501
            datetime=datetime,
            location=location,
            league=league['name'],
            opponent=opponent,
            schedule_info={
                'match_id': str(event['matchId']),
                'league_id': str(event['ligaData']['ligaId']),
                'schedule_league_id': league['id']})

        return e

    @classmethod
    def from_json(cls, event):
        """create an event from a json object"""

        datetime = arrow.get(event.get('datetime'), tzinfo=config.timezone)
        scouter_list = []
        for scouter_name in event.get('scouters') or []:
            if not scouter_name:
                continue
            if scouter_name not in cls._emails:
                logging.warning(
                    f"Unknown scouter name in event at {datetime}: "
                    f"{scouter_name}")
                continue
            scouter_list.append(scouter_name)

        e = cls(
            id=str(event['id']),
            datetime=datetime,
            location=event.get('location') or None,
            league=event.get('league') or None,
            opponent=event.get('opponent') or None,
            scouters=scouter_list,
            schedule_info=event.get('schedule_info'))

        return e

    def as_calendar_event(self):
        """create a representation of the event, that can be passed to the Google Calendar API"""
        event = {}

        event['extendedProperties'] = {'private': {'matchNo': self.id}}
        if self.schedule_info:
            event['extendedProperties']['private'].update({
                'matchId': self.schedule_info.get('match_id'),
                'leagueId': self.schedule_info.get('league_id')})

        event['start'] = {
            'dateTime': self.datetime.isoformat(),
            'timeZone': config.timezone
        }
        event['end'] = {
            'dateTime': self.datetime.shift(hours=2).isoformat(),
            'timeZone': config.timezone
        }

        event['location'] = self.location
        event['summary'] = "Scouting " + (self.league or '')
        event['description'] = self.opponent

        if self.scouters is not None:
            event['attendees'] = []
            for scouter_name in self.scouters:
                if scouter_name not in self._emails:
                    logging.warning(f"Unknown scouter name in event at {self.datetime}: {scouter_name}")  # noqa: E501

                email = self._emails.get(scouter_name)
                if email:
                    event['attendees'].append({
                        "email": email,
                        "displayName": scouter_name
                    })

        event['reminders'] = {
            'useDefault': False,
            'overrides': [{
                'method': 'popup',
                'minutes': 360
            }]
        }

        return event

    def as_vevent(self, sequence=0, notify=True, organizer=None):
        """create a vobject VEVENT component for the CalDAV API
        sequence -> int iCalendar SEQUENCE number
        notify -> bool whether attendees should get an invitation (future events)
        organizer -> str email address of the organizer"""

        event = vobject.iCalendar().add('vevent')
        event.add('uid').value = self.id
        event.add('sequence').value = str(sequence)

        start = self.datetime.to(config.timezone)
        dtstart = event.add('dtstart')
        dtstart.value = start.datetime.replace(tzinfo=None)
        dtstart.params['TZID'] = [config.timezone]
        dtend = event.add('dtend')
        dtend.value = start.shift(hours=2).datetime.replace(tzinfo=None)
        dtend.params['TZID'] = [config.timezone]

        event.add('summary').value = 'Scouting ' + (self.league or '')
        if self.location is not None:
            event.add('location').value = self.location
        if self.opponent is not None:
            event.add('description').value = self.opponent

        if self.schedule_info:
            match_id = self.schedule_info.get('match_id')
            league_id = self.schedule_info.get('league_id')
            if match_id is not None:
                event.add('x-match-id').value = str(match_id)
            if league_id is not None:
                event.add('x-league-id').value = str(league_id)

        if organizer and '@' in organizer:
            org = event.add('organizer')
            org.value = f'mailto:{organizer}'
            org.params['CN'] = [organizer]

        if self.scouters is not None:
            partstat = 'NEEDS-ACTION' if notify else 'ACCEPTED'
            rsvp = 'TRUE' if notify else 'FALSE'
            for scouter_name in self.scouters:
                if scouter_name not in self._emails:
                    logging.warning(f"Unknown scouter name in event at {self.datetime}: {scouter_name}")  # noqa: E501

                email = self._emails.get(scouter_name)
                if email:
                    attendee = event.add('attendee')
                    attendee.value = f'mailto:{email}'
                    attendee.params['CN'] = [scouter_name]
                    attendee.params['CUTYPE'] = ['INDIVIDUAL']
                    attendee.params['ROLE'] = ['REQ-PARTICIPANT']
                    attendee.params['PARTSTAT'] = [partstat]
                    attendee.params['RSVP'] = [rsvp]

        alarm = event.add('valarm')
        alarm.add('action').value = 'DISPLAY'
        alarm.add('trigger').value = datetime.timedelta(minutes=-360)
        alarm.add('description').value = 'Scouting'

        return event

    def as_json(self):
        """return a json representation of the event"""
        return {
            'id': self.id,
            'datetime': self.datetime.format() if self.datetime else None,
            'location': self.location,
            'league': self.league,
            'opponent': self.opponent,
            'scouters': self.scouters or [],
            'schedule_info': self.schedule_info}

    def __str__(self):
        info_list = (
            (i or '')
            for i in (
                str(self.id),
                self.datetime.format() if self.datetime else None,
                self.location,
                self.league,
                self.opponent,
                *(self.scouters or [])))

        return ', '.join(info_list)

    def __eq__(self, rhs):
        """Compare two Event objects
        Returns True if all attributes are equal"""
        compare_scouters = self.scouters is not None and rhs.scouters is not None

        return all([
            self.id == rhs.id,
            self.datetime == rhs.datetime,
            self.location == rhs.location,
            self.league == rhs.league,
            self.opponent == rhs.opponent,
            not compare_scouters or (
                all(s in self.scouters for s in rhs.scouters) and
                len(self.scouters) == len(rhs.scouters))])


class CalendarHandler(GoogleCalendarAPI):
    """Manages the communication with the Google Calendar API
    Failed calendar operations are logged and skipped, failed is set if an operation
    failed since the last connect."""

    def __init__(self, calendar_id):
        super().__init__(calendar_id, config.timezone)
        self._ids = None
        self.failed = False

    def connect(self):
        self.failed = False

        try:
            self._connect_to_service()

        except Exception as e:
            logging.error(
                f"Connection to calendar with ID {self._resource_id} failed: {e}")

            return False

        logging.info(f"Connected to calendar: {self._resource_id}")
        return True

    def add_events(self, events):
        """Add the events to the calendar, failed events are logged and skipped
        Returns the added events"""
        if not self._service:
            return []

        added = []
        for ev in events:
            if not ev.datetime:
                logging.warning(f"Can not add event to calendar {ev}: event has no date")
                continue

            try:
                self._insert_event(ev.as_calendar_event())

            except Exception as e:
                logging.error(f"Can not add event to calendar {ev}: {e}")
                self.failed = True
                continue

            added.append(ev)
            logging.info(f"Added event to calendar:\n\t\t{ev}")

        return added

    def update_events(self, events):
        """Update the events in the calendar, failed events are logged and skipped
        Returns the updated events"""
        if not self._service:
            return []

        updated = []
        for ev in events:
            cal_id = self._ids.get(ev.id)
            if cal_id is None:
                raise ValueError(f"Can not update event {ev.id}: event is not in calendar!")

            try:
                cal_ev = self._get_single_event(cal_id)
                old_ev = Event.from_calendar_event(cal_ev)
                self._update_event(cal_id, ev.as_calendar_event(), cal_ev)

            except Exception as e:
                logging.error(f"Can not update event in calendar {ev}: {e}")
                self.failed = True
                continue

            updated.append(ev)
            logging.info(
                f"Updated event in calendar:\n\t-\t{old_ev}\n\t+\t{ev}")

        return updated

    def delete_events(self, events):
        """Delete the events from the calendar, failed events are logged and skipped"""
        if not self._service:
            return

        for ev in events:
            cal_id = self._ids.get(ev.id)
            if cal_id is None:
                raise ValueError(f"Can not delete event {ev.id}: event is not in calendar!")

            try:
                cal_ev = self._get_single_event(cal_id)
                old_ev = Event.from_calendar_event(cal_ev)
                self._delete_event(cal_id, cal_ev)

            except Exception as e:
                logging.error(f"Can not delete event in calendar {ev}: {e}")
                self.failed = True
                continue

            logging.info(f"Deleted event in calendar:\n\t\t{old_ev}")

    def list_events(self):
        """Return the events in the calendar, or None if the calendar is not available"""
        if not self._service:
            return

        try:
            calendar_events = self._get_all_events()

        except Exception as e:
            logging.error(
                f"Can not read events from calendar with ID {self._resource_id}: {e}")
            return

        self._ids = {}
        events = []
        for ce in calendar_events:
            event = Event.from_calendar_event(ce)

            if event is not None:
                self._ids[event.id] = ce['id']
                events.append(event)

        return events


class CalDavHandler():
    """Manages the communication with a CalDAV API
    password is encrypted with the configured secret key, the username is the organizer
    of the events.
    Failed calendar operations are logged and skipped, failed is set if an operation
    failed since the last connect. A connection error (OSError) disconnects the handler,
    so the remaining operations are skipped as well."""

    def __init__(self, url, calendar_name, username, password):
        self._url = url
        self._calendar_name = calendar_name
        self._username = username
        self._password = password
        self._calendar = None
        self._resources = None
        self.failed = False

    def connect(self):
        self._calendar = None
        self._resources = None
        self.failed = False

        try:
            if not self._url or not self._calendar_name:
                raise LookupError('CalDAV URL or calendar name not set')

            calendar = get_calendar(
                url=self._url,
                username=self._username,
                password=(
                    Fernet(config.secret_key).decrypt(self._password.encode()).decode()
                    if self._password else None),
                calendar_name=self._calendar_name)

            if not calendar:
                raise LookupError('calendar not found')

            supports_scheduling = calendar.client.supports_scheduling()
            resources = {
                event.id: event
                for event in calendar.get_events()}

        except Exception as e:
            logging.error(
                f"Connection to CalDAV calendar {self._calendar_name} failed: {e!r}")

            return False

        if not supports_scheduling:
            logging.warning(
                f"CalDAV server does not support scheduling; "
                f"invitations will not be sent for {self._calendar_name}")

        self._calendar = calendar
        self._resources = resources

        logging.info(f"Connected to calendar: {self._calendar_name}")

        return True

    def add_events(self, events):
        """Add the events to the calendar
        Returns the added events"""
        if not self._is_connected():
            return []

        added = []
        for ev in events:
            if not ev.datetime:
                logging.warning(f"Can not add event to calendar {ev}: event has no date")
                continue

            try:
                notify = self._should_notify(ev.datetime)
                resource = self._calendar.add_event(
                    self._as_calendar_ical(ev, sequence=0, notify=notify))

            except OSError as e:
                self._disconnect(e)
                break

            except Exception as e:
                logging.error(f"Can not add event to calendar {ev}: {e}")
                self.failed = True
                continue

            self._resources[ev.id] = resource
            added.append(ev)

            logging.info(f"Added event to calendar:\n\t\t{ev}")

        return added

    def update_events(self, events):
        """Update the events in the calendar
        Returns the updated events"""
        if not self._is_connected():
            return []

        updated = []
        for ev in events:
            resource = self._resources.get(ev.id)

            if resource is None:
                raise ValueError(f"Can not update event {ev.id}: event is not in calendar!")

            try:
                old_vevent = resource.get_vobject_instance().vevent
                old_ev = Event.from_vevent(old_vevent)
                seq_props = old_vevent.contents.get('sequence')
                sequence = int(seq_props[0].value if seq_props else 0) + 1
                notify = self._should_notify(
                    old_ev.datetime if old_ev else None,
                    ev.datetime)

                resource.data = self._as_calendar_ical(ev, sequence=sequence, notify=notify)
                resource.save(increase_seqno=False)

            except OSError as e:
                self._disconnect(e)
                break

            except Exception as e:
                logging.error(f"Can not update event in calendar {ev}: {e}")
                self.failed = True
                continue

            updated.append(ev)

            logging.info(
                f"Updated event in calendar:\n\t-\t{old_ev}\n\t+\t{ev}")

        return updated

    def delete_events(self, events):
        if not self._is_connected():
            return

        for ev in events:
            resource = self._resources.get(ev.id)

            if resource is None:
                raise ValueError(f"Can not delete event {ev.id}: event is not in calendar!")

            try:
                old_vevent = resource.get_vobject_instance().vevent
                old_ev = Event.from_vevent(old_vevent)

                resource.delete()

            except OSError as e:
                self._disconnect(e)
                break

            except Exception as e:
                logging.error(f"Can not delete event in calendar {ev}: {e}")
                self.failed = True
                continue

            logging.info(f"Deleted event in calendar:\n\t\t{old_ev}")

    def list_events(self):
        if not self._is_connected():
            return

        events = []
        for resource in self._resources.values():
            event = Event.from_vevent(resource.get_vobject_instance().vevent)

            if event is not None:
                events.append(event)

        return events

    def _is_connected(self):
        if self._calendar is None or self._resources is None:
            logging.warning(
                f"CalDAV calendar {self._calendar_name} is not connected")
            return False

        return True

    def _disconnect(self, error):
        logging.error(
            f"Connection to CalDAV calendar {self._calendar_name} lost: {error}")
        self._calendar = None
        self._resources = None
        self.failed = True

    @staticmethod
    def _should_notify(*datetimes):
        now = arrow.now(config.timezone)
        return any(dt is not None and dt > now for dt in datetimes)

    def _as_calendar_ical(self, event, sequence, notify):
        calendar = vobject.iCalendar()
        calendar.add('prodid').value = '-//Scout Sync//'
        calendar.add('version').value = '2.0'
        calendar.add(event.as_vevent(
            sequence=sequence, notify=notify, organizer=self._username))
        return calendar


class ScheduleHandler:
    """manages downloads from the DBB game schedule database
    leagues -> list of schedule league dicts (DatabaseHandler.list_schedule_leagues)
    arenas -> dict arena names by DBB arena id (as string)"""

    _REQUEST_TIMEOUT = config.schedule_request_timeout

    def __init__(self, leagues, arenas):
        self._schedule = []
        self._leagues = leagues
        self._arenas = arenas

    def connect(self):
        api_url = 'https://www.basketball-bund.net/rest'
        schedule_url = f"{api_url}/competition/spielplan/id/{{league_id}}"
        match_info_url = f"{api_url}/match/id/{{match_id}}/matchInfo"
        self._schedule = []
        self._failed_league_downloads = []
        self._failed_match_downloads = []

        with requests.Session() as s:
            for league in self._leagues:
                # get the complete league schedule
                league_name = league['name']
                league_id = league['league_id']
                team_permanent_id = league['team_permanent_id']
                team_season_id = league['team_season_id']
                r = s.get(
                    schedule_url.format(league_id=league_id),
                    timeout=ScheduleHandler._REQUEST_TIMEOUT)

                if r.status_code == 200:
                    try:
                        league_schedule = r.json()
                        if not self._validate_league(league_schedule):
                            raise ValueError()

                    except (json.decoder.JSONDecodeError, ValueError):
                        self._failed_league_downloads.append(str(league_id))
                        logging.warning(f"Can not read schedule for league {league_name} ({league_id})")  # noqa: E501
                        continue
                else:
                    self._failed_league_downloads.append(str(league_id))
                    logging.warning(f"Can not download schedule for league {league_name} ({r.status_code}: {r.reason})")  # noqa: E501
                    continue

                team_matches = []
                for match in league_schedule['data']['matches']:
                    if not self._validate_match(match):
                        try:
                            match_id = match['matchId']
                        except Exception:
                            match_id = None

                        if match_id is not None:
                            self._failed_match_downloads.append(str(match_id))

                        logging.warning(f"Can not read game {match_id} from league {league_name}")
                        continue

                    if (
                            (team_permanent_id and match['homeTeam']['teamPermanentId'] == team_permanent_id) or  # noqa: E501
                            (team_season_id and match['homeTeam']['seasonTeamId'] == team_season_id)):  # noqa: E501
                        team_matches.append(match['matchId'])

                # get the details for each match
                for match_id in team_matches:
                    r = s.get(
                        match_info_url.format(match_id=match_id),
                        timeout=ScheduleHandler._REQUEST_TIMEOUT)

                    if r.status_code == 200:
                        try:
                            match_info = r.json()
                            if not self._validate_match_info(match_info):
                                raise ValueError()

                        except (json.decoder.JSONDecodeError, ValueError):
                            self._failed_match_downloads.append(str(match_id))
                            logging.warning(f"Can not read game details for game {match_id} for league {league_name}")  # noqa: E501
                            continue
                    else:
                        self._failed_match_downloads.append(str(match_id))
                        logging.warning(f"Can not download game details for game {match_id} for league {league_name} ({r.status_code}: {r.reason})")  # noqa: E501
                        continue

                    self._schedule.append((match_info['data'], league))

        logging.info(f"Downloaded {len(self._schedule)} game schedules from {len(self._leagues)} leagues")  # noqa: E501
        return True

    def list_events(self):
        events = []
        for match, league in self._schedule:
            cancelled = any([match['abgesagt'], match['verzicht']])

            if not cancelled:
                events.append(Event.from_DBB_schedule(match, league, self._arenas))

        return events

    def failed(self, match):
        """Check if the match info was downloaded correctly"""
        return (
            match.schedule_info['match_id'] in self._failed_match_downloads or
            match.schedule_info['league_id'] in self._failed_league_downloads)

    def _validate_league(self, league):
        """Check if all relevant properties of the downloaded league
        are present and readable"""
        try:
            if not isinstance(league['data']['matches'], list):
                raise TypeError()

        except Exception:
            return False

        return True

    def _validate_match(self, match):
        """Check if all relevant properties of the downloaded match
        are present and readable"""
        try:
            conditions = [
                match['matchId'] is not None,
                isinstance(match['homeTeam'], dict),
                (
                    match['homeTeam']['teamPermanentId'] is not None or
                    match['homeTeam']['seasonTeamId'] is not None)]

            if not all(conditions):
                raise TypeError()

        except Exception:
            return False

        return True

    def _validate_match_info(self, match_info):
        """Check if all relevant properties of the downloaded match info
        are present and readable"""
        try:
            match_info_data = match_info['data']
            conditions = [
                match_info_data['matchNo'] is not None,
                match_info_data['matchId'] is not None,
                match_info_data['ligaData']['ligaId'] is not None,
                match_info_data['ligaData']['verbandId'] is not None,
                match_info_data['abgesagt'] is not None,
                match_info_data['verzicht'] is not None]

            if not all(conditions):
                raise TypeError()

        except Exception:
            return False

        return True


class DatabaseHandler():
    """Manages the storage in the MariaDB database
    Use as context manager to connect and close the connection. Statements outside of
    transaction() are committed immediately. Unless check_schema is False, the first
    connection of the process fails if the database schema version does not match
    SCHEMA_VERSION.
    The scouters of the events are given by name. The invited flag of a scouter is set if
    the calendar holds an active (not declined) invitation for the scouter."""

    SCHEMA_VERSION = 1
    _SCHEMA_FILE = os.path.join(os.path.dirname(__file__), 'schema.sql')
    _SYNC_LOCK_TIMEOUT = 300
    _schema_checked = False

    def __init__(self, check_schema=True):
        self._connection = None
        self._check_schema = check_schema

    def __enter__(self):
        self._connection = pymysql.connect(
            host=config.database_host,
            port=config.database_port,
            user=config.database_user,
            password=config.database_password,
            database=config.database_name,
            charset='utf8mb4',
            autocommit=True,
            connect_timeout=10,
            cursorclass=DictCursor)

        if self._check_schema and not DatabaseHandler._schema_checked:
            try:
                version = self.get_settings().get('schema_version')
            except pymysql.err.ProgrammingError:
                version = None

            if version != str(self.SCHEMA_VERSION):
                self._connection.close()
                if version is None:
                    raise RuntimeError(
                        f"Database {config.database_name} is not initialised, create the "
                        f"tables with: python -m scout_sync.sync --init-database")

                raise RuntimeError(
                    f"Database {config.database_name} has schema version {version}, "
                    f"expected version {self.SCHEMA_VERSION}")

            DatabaseHandler._schema_checked = True

        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self._connection.open:
            self._connection.close()

    def init_schema(self):
        """Create the tables of schema.sql, the database must not contain any tables"""
        with self._connection.cursor() as cursor:
            cursor.execute('SHOW TABLES')
            if cursor.fetchall():
                raise RuntimeError(
                    f"Database {config.database_name} already contains tables")

            with open(self._SCHEMA_FILE, encoding='utf8') as schema_file:
                schema = re.sub(r'^\s*--.*$', '', schema_file.read(), flags=re.MULTILINE)

            for statement in schema.split(';'):
                if statement.strip():
                    cursor.execute(statement)

        logging.info(f"Created the tables in database {config.database_name}")

    @contextlib.contextmanager
    def transaction(self):
        """Run the enclosed database operations in a single transaction"""
        self._connection.begin()
        try:
            yield

        except BaseException:
            self._connection.rollback()
            raise

        self._connection.commit()

    def lock_sync(self):
        """Acquire the sync lock (shared by all processes using the database),
        which is held until the connection is closed
        Returns False if another sync holds the lock longer than the timeout"""
        with self._connection.cursor() as cursor:
            cursor.execute(
                'SELECT GET_LOCK(%s, %s) AS locked',
                (f'scout_sync.{config.database_name}'[:64], self._SYNC_LOCK_TIMEOUT))
            return cursor.fetchone()['locked'] == 1

    def get_settings(self):
        """Return all settings as dict of name: value"""
        with self._connection.cursor() as cursor:
            cursor.execute('SELECT name, value FROM settings')
            return {row['name']: row['value'] for row in cursor.fetchall()}

    def set_setting(self, name, value):
        with self._connection.cursor() as cursor:
            cursor.execute(
                'INSERT INTO settings (name, value) VALUES (%s, %s) '
                'ON DUPLICATE KEY UPDATE value = VALUES(value)',
                (name, value))

    def list_scouters(self):
        """Return the scouters as dicts with name, email (None if the scouter gets no
        invitations) and active, sorted by name"""
        with self._connection.cursor() as cursor:
            cursor.execute('SELECT name, email, active FROM scouters ORDER BY name')
            return [
                {'name': row['name'], 'email': row['email'], 'active': bool(row['active'])}
                for row in cursor.fetchall()]

    def list_teams(self):
        """Return the teams as dicts with the league scan parameters"""
        list_columns = (
            'verband_ids', 'ligatyp_ids', 'akg_geschlecht_ids', 'altersklasse_ids',
            'spielklasse_ids')
        with self._connection.cursor() as cursor:
            cursor.execute(
                'SELECT id, name, team_permanent_id, default_required_scouters, '
                f'{", ".join(list_columns)} FROM teams ORDER BY id')
            rows = cursor.fetchall()

        for row in rows:
            for column in list_columns:
                row[column] = json.loads(row[column])

        return rows

    def list_schedule_leagues(self):
        """Return the leagues of the DBB schedule as dicts, including the
        team_permanent_id of their team"""
        with self._connection.cursor() as cursor:
            cursor.execute(
                'SELECT l.id, l.name, l.league_id, l.team_id, t.team_permanent_id, '
                'l.team_season_id, l.required_scouters '
                'FROM schedule_leagues l JOIN teams t ON t.id = l.team_id ORDER BY l.id')
            return cursor.fetchall()

    def add_schedule_leagues(self, leagues):
        """Insert the leagues (dicts with name, league_id, team_id and required_scouters)"""
        with self._connection.cursor() as cursor:
            for league in leagues:
                cursor.execute(
                    'INSERT INTO schedule_leagues (name, league_id, team_id, required_scouters) '
                    'VALUES (%(name)s, %(league_id)s, %(team_id)s, %(required_scouters)s)',
                    league)
                logging.info(
                    f"Added schedule league {league['name']} ({league['league_id']})")

    def list_arenas(self):
        """Return the arena names by DBB arena id (as string)"""
        with self._connection.cursor() as cursor:
            cursor.execute('SELECT id, name FROM arenas')
            return {str(row['id']): row['name'] for row in cursor.fetchall()}

    def list_events(self, for_update=False):
        """Return all stored events
        for_update -> bool lock the events until the end of the transaction"""
        with self._connection.cursor() as cursor:
            cursor.execute(
                'SELECT e.id, e.datetime, e.location, e.league, e.opponent, '
                'e.match_id, e.league_id, e.schedule_league_id, c.name AS scouter '
                'FROM events e '
                'LEFT JOIN event_scouters s ON s.event_id = e.id '
                'LEFT JOIN scouters c ON c.id = s.scouter_id '
                'ORDER BY e.datetime, e.id, s.id' + (' FOR UPDATE' if for_update else ''))
            rows = cursor.fetchall()

        events = {}
        for row in rows:
            if row['id'] not in events:
                events[row['id']] = Event(
                    id=row['id'],
                    datetime=(
                        None if row['datetime'] is None
                        else arrow.Arrow.fromdatetime(
                            row['datetime'], tzinfo='UTC').to(config.timezone)),
                    location=row['location'],
                    league=row['league'],
                    opponent=row['opponent'],
                    scouters=[],
                    schedule_info=(
                        None if row['match_id'] is None and row['league_id'] is None
                        else {
                            'match_id': row['match_id'],
                            'league_id': row['league_id'],
                            'schedule_league_id': row['schedule_league_id']}))

            if row['scouter'] is not None:
                events[row['id']].scouters.append(row['scouter'])

        return list(events.values())

    def add_events(self, events, invited=False):
        """Insert the events
        invited -> bool whether the scouters have an active invitation in the calendar"""
        with self._connection.cursor() as cursor:
            for ev in events:
                cursor.execute(
                    'INSERT INTO events (id, datetime, location, league, opponent, '
                    'match_id, league_id, schedule_league_id) '
                    'VALUES (%(id)s, %(datetime)s, %(location)s, %(league)s, %(opponent)s, '
                    '%(match_id)s, %(league_id)s, %(schedule_league_id)s)',
                    self._event_values(ev))
                self._insert_scouters(cursor, ev.id, dict.fromkeys(ev.scouters or []), invited)

                logging.info(f"Added event to database:\n\t\t{ev}")

    def update_events(self, events):
        """Update the stored events, the scouters are kept if they are None
        Unchanged scouters keep their invited flag, added scouters are not invited"""
        with self._connection.cursor() as cursor:
            for ev in events:
                cursor.execute(
                    'UPDATE events SET datetime = %(datetime)s, location = %(location)s, '
                    'league = %(league)s, opponent = %(opponent)s, '
                    'match_id = %(match_id)s, league_id = %(league_id)s, '
                    'schedule_league_id = %(schedule_league_id)s '
                    'WHERE id = %(id)s',
                    self._event_values(ev))

                if ev.scouters is not None:
                    cursor.execute(
                        'SELECT c.name FROM event_scouters s '
                        'JOIN scouters c ON c.id = s.scouter_id WHERE s.event_id = %s',
                        (ev.id,))
                    stored_scouters = [row['name'] for row in cursor.fetchall()]

                    removed_scouters = [s for s in stored_scouters if s not in ev.scouters]
                    if removed_scouters:
                        cursor.execute(
                            'DELETE s FROM event_scouters s '
                            'JOIN scouters c ON c.id = s.scouter_id '
                            'WHERE s.event_id = %s AND c.name IN %s',
                            (ev.id, removed_scouters))

                    self._insert_scouters(
                        cursor, ev.id,
                        [s for s in dict.fromkeys(ev.scouters) if s not in stored_scouters],
                        False)

                logging.info(f"Updated event in database:\n\t\t{ev}")

    def delete_events(self, events):
        """Delete the events and their scouters"""
        with self._connection.cursor() as cursor:
            for ev in events:
                cursor.execute('DELETE FROM events WHERE id = %s', (ev.id,))
                logging.info(f"Deleted event from database:\n\t\t{ev}")

    def remove_declined_scouters(self, event_id, scouters):
        """Remove the scouters from the event, if their declined invitation is their
        current invitation (scouters assigned again after declining are kept)
        Returns the removed scouters"""
        removed = []
        with self._connection.cursor() as cursor:
            for scouter in scouters:
                cursor.execute(
                    'DELETE s FROM event_scouters s JOIN scouters c ON c.id = s.scouter_id '
                    'WHERE s.event_id = %s AND c.name = %s AND s.invited',
                    (event_id, scouter))
                if cursor.rowcount:
                    removed.append(scouter)

        return removed

    def set_invited_scouters(self, event_id, scouters):
        """Set the invited flag for the scouters of the event that have an active
        invitation in the calendar and clear it for all others"""
        with self._connection.cursor() as cursor:
            if scouters:
                cursor.execute(
                    'UPDATE event_scouters s JOIN scouters c ON c.id = s.scouter_id '
                    'SET s.invited = c.name IN %s WHERE s.event_id = %s',
                    (list(scouters), event_id))
            else:
                cursor.execute(
                    'UPDATE event_scouters SET invited = FALSE WHERE event_id = %s',
                    (event_id,))

    @staticmethod
    def _insert_scouters(cursor, event_id, scouters, invited):
        for scouter in scouters:
            cursor.execute(
                'INSERT INTO event_scouters (event_id, scouter_id, invited) '
                'SELECT %s, id, %s FROM scouters WHERE name = %s',
                (event_id, invited, scouter))
            if not cursor.rowcount:
                raise ValueError(f"Unknown scouter for event {event_id}: {scouter}")

    @staticmethod
    def _event_values(event):
        schedule_info = event.schedule_info or {}
        return {
            'id': event.id,
            'datetime': (
                None if event.datetime is None
                else event.datetime.to('UTC').naive),
            'location': event.location,
            'league': event.league,
            'opponent': event.opponent,
            'match_id': schedule_info.get('match_id'),
            'league_id': schedule_info.get('league_id'),
            'schedule_league_id': schedule_info.get('schedule_league_id')}


def sync(source):
    """Synchronise the database with the source and the calendar with the database.
    valid sources are 'schedule' (DBB schedule) and 'database' (calendar only).
    The scouters who declined their invitation in the calendar are removed from the
    database events. If the calendar is not available, only the database is updated.
    Without schedule leagues in the database, the schedule is not downloaded.
    Returns True if the calendar was updated without errors, False if the sync was
    skipped or the calendar could not be updated completely."""

    start_time = time.time()
    logging.info(f"Starting sync from {source}")

    if source not in ('schedule', 'database'):
        raise ValueError(f"Invalid value for source: {source}!")

    with DatabaseHandler() as db_hdl:
        if not db_hdl.lock_sync():
            logging.warning('Skipping sync: another sync is still running')
            return False

        scouters = db_hdl.list_scouters()
        Event.set_scouters(scouters)
        if config.calendar_backend == 'caldav':
            settings = db_hdl.get_settings()
            calendar_hdl = CalDavHandler(
                url=settings.get('caldav_url'),
                calendar_name=settings.get('caldav_calendar_name'),
                username=settings.get('caldav_username'),
                password=settings.get('caldav_password'))
        else:
            calendar_hdl = CalendarHandler(config.calendar_id)

        schedule_leagues = db_hdl.list_schedule_leagues() if source == 'schedule' else []
        if source == 'schedule' and not schedule_leagues:
            logging.warning('Skipping the schedule download: no schedule leagues in the database')

        if schedule_leagues:
            schedule_hdl = ScheduleHandler(schedule_leagues, db_hdl.list_arenas())
            if not schedule_hdl.connect():
                raise RuntimeError('DBB schedule download failed.')

            schedule_events = {e.id: e for e in schedule_hdl.list_events()}
            db_events = {e.id: e for e in db_hdl.list_events()}

            new_events = []
            update_events = []
            delete_events = []

            # determine which events to add and update, the scouters are kept
            for sch_id, sch_ev in schedule_events.items():
                if sch_id not in db_events:
                    new_events.append(sch_ev)

                elif (
                        sch_ev != db_events[sch_id] or
                        sch_ev.schedule_info != db_events[sch_id].schedule_info):
                    update_events.append(sch_ev)

            # determine which events to delete
            for db_id, db_ev in db_events.items():
                if db_id not in schedule_events:
                    # ignore events that are not part of a DBB schedule or where the download failed
                    if db_ev.schedule_info is None or schedule_hdl.failed(db_ev):
                        continue

                    delete_events.append(db_ev)

            with db_hdl.transaction():
                db_hdl.add_events(new_events)
                db_hdl.update_events(update_events)
                db_hdl.delete_events(delete_events)

        calendar_events = calendar_hdl.list_events() if calendar_hdl.connect() else None
        if calendar_events is None:
            logging.warning('Calendar not available: the calendar update is postponed')
            return False

        calendar_events = {e.id: e for e in calendar_events}
        db_events = {e.id: e for e in db_hdl.list_events()}

        # remove the scouters who declined the invitation in the calendar
        removed_scouters = 0
        with db_hdl.transaction():
            for cal_id, cal_ev in calendar_events.items():
                if cal_id not in db_events or not cal_ev.declined_scouters:
                    continue

                for scouter in db_hdl.remove_declined_scouters(cal_id, cal_ev.declined_scouters):
                    logging.info(
                        f"{scouter} declined the invitation for event:\n\t\t{db_events[cal_id]}")
                    removed_scouters += 1

        if removed_scouters:
            db_events = {e.id: e for e in db_hdl.list_events()}

        new_events = [
            db_ev for db_id, db_ev in db_events.items()
            if db_id not in calendar_events]
        update_events = [
            db_ev for db_id, db_ev in db_events.items()
            if db_id in calendar_events and db_ev != calendar_events[db_id]]
        delete_events = [
            cal_ev for cal_id, cal_ev in calendar_events.items()
            if cal_id not in db_events]

        written_events = (
            calendar_hdl.add_events(new_events) +
            calendar_hdl.update_events(update_events))
        calendar_hdl.delete_events(delete_events)

        # remember which scouters have an active invitation in the calendar
        email_scouters = {scouter['name'] for scouter in scouters if scouter['email']}
        invited_scouters = {cal_id: cal_ev.scouters for cal_id, cal_ev in calendar_events.items()}
        invited_scouters.update({
            ev.id: [name for name in ev.scouters if name in email_scouters]
            for ev in written_events})
        with db_hdl.transaction():
            for db_id, db_ev in db_events.items():
                if db_ev.scouters:
                    db_hdl.set_invited_scouters(db_id, invited_scouters.get(db_id) or [])

    end_time = time.time()
    logging.info(f"Sync finished ({(end_time-start_time):.0f}s)")

    return not calendar_hdl.failed
