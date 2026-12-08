from argparse import ArgumentParser
from getpass import getpass
from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash
from .sync import sync, DatabaseHandler
from .google_api import refresh_oauth_token
from ..config import config

parser = ArgumentParser()
parser.add_argument('--from', dest='source',
                    choices=['schedule', 'database', 'cache'],
                    help="'cache' is an alias for 'database'")
parser.add_argument('--refresh-credentials', action='store_true')
parser.add_argument('--init-database', action='store_true',
                    help='create the tables in the empty database')
parser.add_argument('--set-password', choices=['submit', 'caldav'],
                    help='store the password for submitting from the webpage (hashed) '
                         'or for the CalDAV server (encrypted with the secret key)')

ARGS = parser.parse_args()

if ARGS.init_database:
    with DatabaseHandler(check_schema=False) as db_hdl:
        db_hdl.init_schema()

    print('Database tables created')

if ARGS.set_password:
    password = getpass(f'{ARGS.set_password} password: ')
    if not password or password != getpass('repeat password: '):
        parser.exit(1, 'Passwords are empty or do not match\n')

    if ARGS.set_password == 'submit':
        setting, value = 'submit_pw', generate_password_hash(password)
    elif not config.secret_key:
        parser.exit(1, 'secret_key (or SECRET_KEY) is not configured\n')
    else:
        setting = 'caldav_password'
        value = Fernet(config.secret_key).encrypt(password.encode()).decode()

    with DatabaseHandler() as db_hdl:
        db_hdl.set_setting(setting, value)

    print(f'{ARGS.set_password} password stored')

if ARGS.refresh_credentials:
    credentials = refresh_oauth_token()
    print(credentials.to_json())

if ARGS.source:
    sync('database' if ARGS.source == 'cache' else ARGS.source)

if not (ARGS.source or ARGS.refresh_credentials or ARGS.init_database or ARGS.set_password):
    parser.print_usage()
