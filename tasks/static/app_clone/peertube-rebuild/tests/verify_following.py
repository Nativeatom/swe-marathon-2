"""Verify local channel subscriptions without creating media fixtures."""
import json
from pathlib import Path
import socket
import tempfile

import verify as auth


def run() -> list[dict]:
    """Exercise authentication, isolation, idempotency and restart persistence.

    Starts disposable service processes with a temporary database and returns
    ordered assertion records. Failed assertions raise immediately.
    """
    root = Path(__file__).resolve().parents[1]
    auth.app = root / 'solution/server.py'
    auth.results = []
    with tempfile.TemporaryDirectory() as temp:
        auth.database = Path(temp) / 'state.sqlite3'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            auth.port = sock.getsockname()[1]
        auth.base = f'http://127.0.0.1:{auth.port}'
        with (Path(temp) / 'server.log').open('w') as auth.log:
            process = auth.start()
            try:
                tokens = {}
                for name in ('Alice', 'bob', 'eve'):
                    credentials = {'username': name, 'password': 'local-test-password'}
                    auth.expect(f'{name} registration', auth.request('POST', '/api/register', credentials)[0], 201)
                    tokens[name] = auth.request('POST', '/api/login', credentials)[1]['access_token']
                a, b, e = (tokens[name] for name in ('Alice', 'bob', 'eve'))
                status, channel = auth.request('POST', '/api/channels', {'name': 'Alice channel'}, a)
                auth.expect('channel created', status, 201)
                cid = channel['id']
                follow = f'/api/channels/{cid}/follow'
                listing = '/api/me/following'
                followers = f'/api/channels/{cid}/followers'
                auth.expect('own channels', auth.request('GET', '/api/me/channels', token=a)[1]['data'], [channel])
                auth.expect('no owned channels', auth.request('GET', '/api/me/channels', token=b)[1]['data'], [])
                auth.expect('anonymous followers denied', auth.request('GET', followers)[0], 401)
                auth.expect('non-owner followers denied', auth.request('GET', followers, token=b)[0], 403)
                row = channel | {'owner_username': 'Alice'}
                auth.expect('anonymous follow rejected', auth.request('PUT', follow)[0], 401)
                auth.expect('anonymous list rejected', auth.request('GET', listing)[0], 401)
                auth.expect('anonymous unfollow rejected', auth.request('DELETE', follow)[0], 401)
                auth.expect('nonexistent channel rejected', auth.request('PUT', '/api/channels/9999/follow', token=b)[0], 404)
                auth.expect('self follow rejected', auth.request('PUT', follow, token=a)[0], 400)
                auth.expect('spoofed follower rejected', auth.request('PUT', follow, {'user_id': 1}, b)[0], 400)
                auth.expect('bob follows', auth.request('PUT', follow, token=b), (200, {'channel_id': cid, 'following': True}))
                auth.expect('duplicate follow idempotent', auth.request('PUT', follow, token=b)[0], 200)
                bob = auth.request('GET', '/api/me', token=b)[1]
                auth.expect('public profile with no channel', auth.request('GET', f'/api/users/{bob["id"]}')[1],
                            bob | {'channels': []})
                auth.expect('public profile lists owned channels', auth.request('GET', f'/api/users/{channel["owner_id"]}')[1],
                            {'id': channel['owner_id'], 'username': 'Alice', 'channels': [{'id': cid, 'name': channel['name']}]})
                auth.expect('unknown profile', auth.request('GET', '/api/users/99999')[0], 404)
                auth.expect('owner sees one follower', auth.request('GET', followers, token=a)[1]['data'], [bob])
                auth.expect('one subscription', auth.request('GET', listing, token=b)[1]['data'], [row])
                auth.expect('other account isolated', auth.request('GET', listing, token=e)[1]['data'], [])
                auth.expect('owner account isolated', auth.request('GET', listing, token=a)[1]['data'], [])
                auth.expect('other user unfollow idempotent', auth.request('DELETE', follow, token=e)[0], 204)
                auth.expect('bob membership unaffected', auth.request('GET', listing, token=b)[1]['data'], [row])
                auth.expect('follow does not grant channel edit', auth.request('PATCH', f'/api/channels/{cid}', {'name': 'stolen'}, b)[0], 403)
                process.terminate()
                process.wait(timeout=5)
                process = auth.start()
                auth.expect('subscription persists', auth.request('GET', listing, token=b)[1]['data'], [row])
                auth.expect('bob unfollows', auth.request('DELETE', follow, token=b)[0], 204)
                auth.expect('owner sees unfollow', auth.request('GET', followers, token=a)[1]['data'], [])
                auth.expect('repeated unfollow idempotent', auth.request('DELETE', follow, token=b)[0], 204)
                process.terminate()
                process.wait(timeout=5)
                process = auth.start()
                auth.expect('unfollow persists', auth.request('GET', listing, token=b)[1]['data'], [])
            finally:
                process.terminate()
                process.wait(timeout=5)
    return auth.results


if __name__ == '__main__':
    results = run()
    output = Path(__file__).resolve().parents[1] / 'experiment/following-results.json'
    output.write_text(json.dumps(results, indent=2))
    print(f'{len(results)} subscription assertions passed')
