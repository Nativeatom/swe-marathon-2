"""Exercise VOD interactions against an isolated copy of the real Spring scenario."""
import argparse
import concurrent.futures
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

import verify as auth

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'solution'))
from security import password_matches


def clone_scenario(source: Path, destination: Path) -> dict:
    """Copy the actual demo records and verify that fixture credentials match."""
    accounts = json.loads((ROOT / 'tests/test_accounts.json').read_text())['accounts']
    with sqlite3.connect(source) as original, sqlite3.connect(destination) as copied:
        original.backup(copied)
        for account in accounts:
            name, password = account['username'], account['password']
            row = copied.execute('SELECT salt,hash FROM users WHERE username=?', (name,)).fetchone()
            if row is None:
                raise RuntimeError(f'Missing test account {name}')
            if not password_matches(password, *row):
                raise RuntimeError(f"Test credentials do not match {name}")
    return {account['username']: account['password'] for account in accounts}


def run(source: Path) -> list[dict]:
    auth.app = ROOT / 'solution/server.py'
    auth.results = []
    with tempfile.TemporaryDirectory() as temp:
        auth.database = Path(temp) / 'state.sqlite3'
        accounts = clone_scenario(source, auth.database)
        with auth.socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            auth.port = sock.getsockname()[1]
        auth.base = f'http://127.0.0.1:{auth.port}'
        with (Path(temp) / 'server.log').open('w') as auth.log:
            process = auth.start()
            try:
                tokens = {name: auth.request('POST', '/api/login', {'username': name, 'password': password})[1]['access_token']
                          for name, password in accounts.items()}
                a, b, j, m, d = (tokens[name] for name in ('Alice', 'bob', 'Josh', 'Michael', 'Diana'))
                with sqlite3.connect(auth.database) as db:
                    video, other = (db.execute('''SELECT videos.id FROM videos JOIN channels ON channels.id=videos.channel_id
                        JOIN users ON users.id=channels.owner_id WHERE users.username=? AND videos.status='ready' AND videos.privacy='public'
                        ORDER BY videos.id LIMIT 1''', (name,)).fetchone()[0] for name in ('Alice', 'Josh'))
                    # Isolate interactions from any existing demo interaction data.
                    for table in ('video_comments', 'video_ratings'):
                        db.execute(f'DELETE FROM {table}')
                path = '/api/videos/' + video
                other_path = '/api/videos/' + other
                def check(name, method, suffix, expected, body=None, token=''):
                    result = auth.request(method, path + suffix, body, token)
                    auth.expect(name, result[0], expected)
                    return result[1]
                def snapshot(token=''):
                    return check('read interaction snapshot', 'GET', '/interactions', 200, token=token)
                def counts(token=''):
                    result = snapshot(token)
                    return result['upvotes'], result['downvotes'], result['rating']
                auth.expect('empty anonymous summary', counts(), (0, 0, None))
                check('anonymous comment denied', 'POST', '/comments', 401, {'text': 'no'})
                check('anonymous vote denied', 'PUT', '/rate', 401, {'rating': 'like'})
                check('spoofed identity rejected', 'POST', '/comments', 400, {'text': 'x', 'user_id': 1}, b)
                check('blank rejected', 'POST', '/comments', 400, {'text': '   '}, b)
                check('oversized rejected', 'POST', '/comments', 400, {'text': 'x' * 1001}, b)
                comment = check('bob comment', 'POST', '/comments', 201, {'text': '<b>Spring!</b>'}, b)
                auth.expect('authenticated author and exact text', (comment['username'], comment['body']), ('bob', '<b>Spring!</b>'))
                reply = check('Diana reply', 'POST', '/comments', 201, {'text': 'Agreed', 'parent_id': comment['id']}, d)
                auth.expect('reply author and thread', (reply['username'], reply['parent_id']), ('Diana', comment['id']))
                check('invalid thread', 'POST', '/comments', 404, {'text': 'x', 'parent_id': 999999999}, b)
                auth.expect('cross-video reply rejected', auth.request('POST', other_path+'/comments', {'text': 'x', 'parent_id': comment['id']}, j)[0], 404)
                check('unrelated user cannot delete', 'DELETE', f"/comments/{comment['id']}", 403, token=m)
                check('bob cannot delete Diana reply', 'DELETE', f"/comments/{reply['id']}", 403, token=b)
                check('bob cannot edit video', 'PATCH', '', 403, {'title': 'stolen'}, b)
                check('bob cannot delete video', 'DELETE', '', 403, token=b)
                check('bob likes', 'PUT', '/rate', 204, {'rating': 'like'}, b)
                with concurrent.futures.ThreadPoolExecutor(4) as pool:
                    responses = list(pool.map(lambda _: auth.request('PUT', path+'/rate', {'rating': 'like'}, b)[0], range(4)))
                auth.expect('concurrent repeated votes succeed', responses, [204]*4)
                auth.expect('one vote per user', counts(b), (1, 0, 'like'))
                check('Josh likes', 'PUT', '/rate', 204, {'rating': 'like'}, j)
                check('Diana dislikes', 'PUT', '/rate', 204, {'rating': 'dislike'}, d)
                auth.expect('aggregate counts independent of viewer', counts(m), (2, 1, None))
                check('Bob changes rating', 'PUT', '/rate', 204, {'rating': 'dislike'}, b)
                auth.expect('switch decrements previous rating', counts(b), (1, 2, 'dislike'))
                check('Diana removes vote', 'DELETE', '/rate', 204, token=d)
                check('repeated removal idempotent', 'DELETE', '/rate', 204, token=d)
                auth.expect('final count', counts(a), (1, 1, None))
                auth.expect('other video isolated', auth.request('GET', other_path+'/interactions', token=b)[1],
                            {'comments': [], 'upvotes': 0, 'downvotes': 0, 'rating': None})
                check('invalid rating rejected', 'PUT', '/rate', 400, {'rating': 'invalid'}, b)
                before = snapshot(b)
                process.terminate()
                process.wait(timeout=5)
                process = auth.start()
                auth.expect('comments and ratings survive restart', snapshot(b), before)
                title = auth.request('GET', path, token=a)[1]['title']
                check('owner makes private', 'PUT', '', 200, {'title': title, 'privacy': 'private'}, a)
                for name, token in [('anonymous', ''), ('bob', b)]:
                    check(name+' private interactions hidden', 'GET', '/interactions', 404, token=token)
                    check(name+' private comments denied', 'POST', '/comments', 404, {'text': 'private'}, token)
                    check(name+' private votes denied', 'PUT', '/rate', 404, {'rating': 'like'}, token)
                auth.expect('owner still sees private interactions', counts(a), (1, 1, None))
                check('owner restores public', 'PUT', '', 200, {'title': title, 'privacy': 'public'}, a)
                check('Diana deletes own reply', 'DELETE', f"/comments/{reply['id']}", 204, token=d)
                check('Alice moderates bob comment', 'DELETE', f"/comments/{comment['id']}", 204, token=a)
                auth.expect('comments deleted', snapshot()['comments'], [])
                root = check('new thread', 'POST', '/comments', 201, {'text': 'thread'}, b)
                check('new reply', 'POST', '/comments', 201, {'text': 'reply', 'parent_id': root['id']}, j)
                check('author removes entire thread', 'DELETE', f"/comments/{root['id']}", 204, token=b)
                auth.expect('thread replies removed', snapshot()['comments'], [])
                check('comment before deleting video', 'POST', '/comments', 201, {'text': 'cleanup'}, b)
                check('owner deletes copied video', 'DELETE', '', 204, token=a)
                check('deleted interactions unavailable', 'GET', '/interactions', 404)
                with sqlite3.connect(auth.database) as db:
                    for table in ('video_comments', 'video_ratings'):
                        auth.expect(table+' cleaned up', db.execute(f'SELECT COUNT(*) FROM {table} WHERE video_id=?', (video,)).fetchone()[0], 0)
            finally:
                process.terminate()
                process.wait(timeout=5)
    return auth.results


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-db', type=Path, default=ROOT / 'experiment/local-ui.sqlite3')
    args = parser.parse_args()
    results = run(args.source_db)
    (ROOT / 'experiment/vod-interactions-results.json').write_text(json.dumps(results, indent=2))
    print(f'{len(results)} VOD interaction assertions passed')
