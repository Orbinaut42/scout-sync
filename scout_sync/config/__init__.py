import os
from configparser import ConfigParser

CONFIG_FILE = 'scout_sync.cfg'


class Config:
    """Provides application configuration values."""

    def __init__(self, config_file):
        config_parser = ConfigParser(interpolation=None)
        config_parser.optionxform = str
        config_path = os.path.join(__path__[0], config_file)
        config_parser.read(config_path, encoding='utf8')

        # read calendar auth infos and secrets from environment variables
        if not config_parser.get('COMMON', 'secret_key', fallback=None):
            config_parser['COMMON']['secret_key'] = os.getenv(
                'SECRET_KEY', default='')

        if not config_parser.get('GOOGLE_API', 'oauth_info', fallback=None):
            config_parser['GOOGLE_API']['oauth_info'] = os.getenv(
                'OAUTH_INFO', default='')

        if not config_parser.get('GOOGLE_API', 'service_account_info', fallback=None):
            config_parser['GOOGLE_API']['service_account_info'] = os.getenv(
                'SERVICE_ACCOUNT_INFO', default='')

        if not config_parser.has_section('DATABASE'):
            config_parser.add_section('DATABASE')

        for key, default in (
                ('host', 'localhost'),
                ('port', '3306'),
                ('user', ''),
                ('password', ''),
                ('name', '')):
            if not config_parser.get('DATABASE', key, fallback=None):
                config_parser['DATABASE'][key] = os.getenv(
                    f'DATABASE_{key.upper()}', default=default)

        self._config_parser = config_parser

    @property
    def log_file(self):
        return self._config_parser.get('COMMON', 'log_file')

    @property
    def timezone(self):
        return self._config_parser.get('COMMON', 'timezone')

    @property
    def port(self):
        return self._config_parser.getint('COMMON', 'port')

    @property
    def schedule_request_timeout(self):
        return self._config_parser.getint('COMMON', 'schedule_request_timeout')

    @property
    def secret_key(self):
        return self._config_parser.get('COMMON', 'secret_key')

    @property
    def calendar_backend(self):
        backend = self._config_parser.get(
            'COMMON', 'calendar_backend', fallback='caldav').strip().lower()
        if backend not in ('google', 'caldav'):
            raise ValueError(
                f"Invalid calendar_backend '{backend}': "
                f"expected 'google' or 'caldav'")

        return backend

    @property
    def oauth_info(self):
        return self._config_parser.get('GOOGLE_API', 'oauth_info', fallback=None)

    @property
    def service_account_info(self):
        return self._config_parser.get(
            'GOOGLE_API', 'service_account_info', fallback=None)

    @property
    def calendar_id(self):
        return self._config_parser.get('CALENDAR', 'id')

    @property
    def database_host(self):
        return self._config_parser.get('DATABASE', 'host')

    @property
    def database_port(self):
        return self._config_parser.getint('DATABASE', 'port')

    @property
    def database_user(self):
        return self._config_parser.get('DATABASE', 'user')

    @property
    def database_password(self):
        return self._config_parser.get('DATABASE', 'password')

    @property
    def database_name(self):
        return self._config_parser.get('DATABASE', 'name')

    @property
    def sync_interval(self):
        if not self._config_parser.has_section('SYNC_JOB'):
            return None
        return self._config_parser.getint('SYNC_JOB', 'interval', fallback=None)

    @property
    def calendar_retry_interval(self):
        return self._config_parser.getint(
            'SYNC_JOB', 'calendar_retry_interval', fallback=5)

    @property
    def scan_leagues_interval(self):
        return self._config_parser.getint(
            'SCAN_LEAGUES_JOB', 'interval', fallback=None)


config = Config(CONFIG_FILE)

__all__ = ['config']
