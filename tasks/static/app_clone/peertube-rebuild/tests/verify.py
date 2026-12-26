"""HTTP behavioral checks against an independently launched application process."""
import concurrent.futures
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import urllib.error


def request(method: str, path: str, body: dict | None = None, token: str = '') -> tuple[int, dict]:
    """Send JSON to the test server and return HTTP status and decoded body."""
    req = urllib.request.Request(base+path, data=json.dumps(body).encode() if body is not None else None, method=method, headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
    try:
        response = urllib.request.urlopen(req,timeout=10)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        raw = response.read()
        return response.status, json.loads(raw) if raw else {}


def start() -> subprocess.Popen:
    """Start a fresh application process against the same persistent test database."""
    process = subprocess.Popen([sys.executable,str(app),'--port',str(port),'--db',str(database)],stdout=log,stderr=log)
    for _ in range(100):
        try:
            if request('GET','/health')[0] == 200: return process
        except OSError: pass
        time.sleep(.05)
    process.terminate()
    process.wait()
    raise RuntimeError('Server did not become ready')


def expect(name: str, actual: object, expected: object) -> None:
    """Record one observable assertion; fail immediately on an incorrect result."""
    assert actual == expected, f'{name}: {actual!r} != {expected!r}'
    results.append({'case':name,'status':'PASS'})


if __name__ == '__main__':
    app = Path(os.environ.get('APP_SERVER', str(Path(__file__).resolve().parents[1]/'solution/server.py')))
    results = []
    with tempfile.TemporaryDirectory() as temp:
        database = Path(temp)/'state.sqlite3'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); port = sock.getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        with open(Path(temp)/'server.log','w') as log:
            process = start()
            try:
                alice = {'username':'alice','password':'correct-password'}
                bob = {'username':'bob','password':'different-password'}
                expect('register',request('POST','/api/register',alice)[0],201)
                expect('second account',request('POST','/api/register',bob)[0],201)
                for username, password, expected in [
                    ('Alice', 'x' * 8, 201), ('a_1', 'x' * 128, 201), ('a' * 32, 'x' * 8, 201),
                    ('ab', 'x' * 8, 400), ('a' * 33, 'x' * 8, 400), ('非ASCII', 'x' * 8, 400),
                    ('short_password', 'x' * 7, 400), ('long_password', 'x' * 129, 400),
                ]:
                    status, _ = request('POST', '/api/register', {'username': username, 'password': password})
                    expect(f'registration boundary {username}, password length {len(password)}', status, expected)
                expect('duplicate',request('POST','/api/register',alice)[0],409)
                expect('role escalation',request('POST','/api/register',alice|{'role':'admin'})[0],400)
                expect('bad credentials',request('POST','/api/login',alice|{'password':'wrong'})[0],401)
                expect('anonymous me',request('GET','/api/me')[0],401)
                expect('forged token',request('GET','/api/me',token='fake')[0],401)
                a = request('POST','/api/login',alice)[1]['access_token']
                a2 = request('POST','/api/login',alice)[1]['access_token']
                b = request('POST','/api/login',bob)[1]['access_token']
                expect('unique sessions',len({a,a2,b}),3)
                expect('current user',request('GET','/api/me',token=a)[1]['username'],'alice')
                expect('anonymous create',request('POST','/api/channels',{'name':'first'})[0],401)
                channel = request('POST','/api/channels',{'name':'first'},a)[1]
                path = '/api/channels/'+str(channel['id'])
                for name, expected in [(' ', 400), ('x', 200), ('x' * 100, 200), ('x' * 101, 400)]:
                    expect(f'channel name length {len(name)}, blank {not name.strip()}',
                           request('PATCH', path, {'name': name}, a)[0], expected)
                for title, expected in [(' ', 400), ('x', 201), ('x' * 200, 201), ('x' * 201, 400)]:
                    expect(f'live title length {len(title)}, blank {not title.strip()}',
                           request('POST', path + '/lives', {'title': title}, a)[0], expected)
                expect('owner spoof',request('POST','/api/channels',{'name':'bad','owner_id':1},b)[0],400)
                expect('cross-user write',request('PATCH',path,{'name':'stolen'},b)[0],403)
                expect('anonymous write',request('PATCH',path,{'name':'stolen'})[0],401)
                expect('owner write',request('PATCH',path,{'name':'updated'},a)[0],200)
                expect('public read',request('GET',path)[1]['name'],'updated')
                expect('logout',request('POST','/api/logout',{},a)[0],204)
                expect('revoked session',request('GET','/api/me',token=a)[0],401)
                expect('independent session',request('GET','/api/me',token=a2)[0],200)
                process.terminate(); process.wait(timeout=5)
                process = start()
                expect('persistent account',request('POST','/api/login',alice)[0],200)
                expect('persistent resource',request('GET',path)[1],channel|{'name':'updated'})
                expect('persistent revocation',request('GET','/api/me',token=a)[0],401)
                expect('persistent session',request('GET','/api/me',token=a2)[0],200)
                with concurrent.futures.ThreadPoolExecutor(4) as pool:
                    futures = [pool.submit(request,'POST','/api/register',{'username':'race','password':'concurrent-password'}) for _ in range(4)]
                    expect('concurrent duplicate',sorted(f.result()[0] for f in futures),[201,409,409,409])
                # Oracle-only storage audit; behavioral checks above do not assume a schema.
                with sqlite3.connect(database) as db:
                    rows = db.execute('SELECT salt,hash FROM users').fetchall()
                    expect('salt uniqueness',len({r[0] for r in rows}),len(rows))
                    expect('password not plaintext',all(r[1] not in (alice['password'],bob['password']) and len(r[1])==64 for r in rows),True)
                    db.execute('UPDATE sessions SET expires=0')
                expect('expired token',request('GET','/api/me',token=a2)[0],401)
            finally:
                process.terminate(); process.wait(timeout=5)
    print(json.dumps({'passed':len(results),'cases':results},indent=2))
