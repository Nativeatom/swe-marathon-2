"""Provision demo accounts through the application API in a persistent test database."""
import argparse
import json
from pathlib import Path
import socket

import verify as auth


def provision(database: Path) -> list[dict]:
    """Register and verify every configured account against a local service.

    Existing accounts are accepted only when their configured password works.
    The service runs on an ephemeral loopback port and stops on completion.
    Results contain user IDs and names, without passwords or session tokens.
    """
    root = Path(__file__).resolve().parents[1]
    accounts = json.loads((Path(__file__).parent / 'test_accounts.json').read_text())['accounts']
    database.parent.mkdir(parents=True, exist_ok=True)
    auth.app = root / 'solution/server.py'
    auth.database = database
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        auth.port = sock.getsockname()[1]
    auth.base = f'http://127.0.0.1:{auth.port}'
    results = []
    with (database.parent / 'test-account-setup.log').open('a') as auth.log:
        process = auth.start()
        try:
            for account in accounts:
                credentials = {key: account[key] for key in ('username', 'password')}
                name = credentials['username']
                status, _ = auth.request('POST', '/api/register', credentials)
                if status not in (201, 409):
                    raise RuntimeError(f'Failed to register {name}: HTTP {status}')
                login_status, session = auth.request('POST', '/api/login', credentials)
                if login_status != 200:
                    raise RuntimeError(f'Configured login failed for {name}: HTTP {login_status}')
                token = session['access_token']
                try:
                    me_status, me = auth.request('GET', '/api/me', token=token)
                    if me_status != 200 or me.get('username') != name:
                        raise RuntimeError(f'Identity verification failed for {name}')
                    results.append({'id': me['id'], 'username': name, 'registration': 'created' if status == 201 else 'existing', 'login': 'PASS'})
                finally:
                    auth.request('POST', '/api/logout', {}, token)
        finally:
            process.terminate()
            process.wait(timeout=5)
    return results


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=root / 'experiment/local-ui.sqlite3', help='Persistent SQLite test database')
    arguments = parser.parse_args()
    database = arguments.db.resolve()
    results = provision(database)
    output = database.parent / 'test-account-setup-results.json'
    output.write_text(json.dumps(results, indent=2) + '\n')
    print(json.dumps({'database': str(database), 'accounts': results}, indent=2))
