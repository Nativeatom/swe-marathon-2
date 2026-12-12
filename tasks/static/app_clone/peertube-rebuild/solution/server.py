"""Offline authentication service using Python's standard library and SQLite."""
import argparse
import base64
import binascii
import html
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from media import initialize, process_video
import json
import re
import secrets
import sqlite3
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from security import password_hash, password_matches, token_hash


class Failure(Exception):
    """Carry a public HTTP error from domain dispatch to the HTTP adapter."""
    def __init__(self, status: int, message: str) -> None:
        """Store the response status and public error message."""
        self.status, self.message = status, message


def fields(body: dict, expected: set[str]) -> None:
    """Reject absent, extra, or non-string input fields before any mutation."""
    if set(body) != expected or any(not isinstance(v, str) for v in body.values()):
        raise Failure(400, 'Invalid fields')


def dispatch(db: sqlite3.Connection, method: str, path: str, body: dict, token: str) -> tuple[int, dict]:
    """Execute one API operation inside a caller-owned database transaction."""
    if method == 'GET' and path == '/health':
        return 200, {'status': 'ok'}
    if method == 'POST' and path in ('/api/register', '/api/login'):
        fields(body, {'username', 'password'})
        username, password = body['username'], body['password']
        if path.endswith('register'):
            if not re.fullmatch(r'[A-Za-z0-9_]{3,32}', username) or not 8 <= len(password) <= 128:
                raise Failure(400, 'Invalid credentials format')
            salt = secrets.token_hex(16)
            try:
                cursor = db.execute('INSERT INTO users(username,salt,hash) VALUES(?,?,?)', (username,salt,password_hash(password,salt)))
            except sqlite3.IntegrityError:
                raise Failure(409, 'Username exists')
            return 201, {'id': cursor.lastrowid, 'username': username}
        user = db.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
        if not user or not password_matches(password, user['salt'], user['hash']):
            raise Failure(401, 'Invalid credentials')
        value = secrets.token_urlsafe(32)
        db.execute('INSERT INTO sessions VALUES(?,?,?)', (token_hash(value), user['id'], time.time()+86400))
        return 200, {'access_token': value, 'token_type': 'Bearer', 'expires_in': 86400}
    match = re.fullmatch(r'/api/channels/([1-9][0-9]*)', path)
    if method == 'GET' and match:
        row = db.execute('SELECT * FROM channels WHERE id=?', (int(match[1]),)).fetchone()
        if not row: raise Failure(404, 'Channel not found')
        return 200, dict(row)
    if (method,path) not in {('GET','/api/me'),('POST','/api/logout'),('POST','/api/channels')} and not (method == 'PATCH' and match):
        raise Failure(404, 'Not found')
    user = db.execute('SELECT users.id,username FROM sessions JOIN users ON users.id=sessions.user_id WHERE token=? AND expires>?', (token_hash(token),time.time())).fetchone() if token else None
    if not user: raise Failure(401, 'Authentication required')
    if path == '/api/me': return 200, dict(user)
    if path == '/api/logout':
        fields(body,set())
        db.execute('DELETE FROM sessions WHERE token=?', (token_hash(token),))
        return 204, {}
    fields(body, {'name'})
    if not body['name'].strip() or len(body['name']) > 100: raise Failure(400, 'Invalid channel name')
    if method == 'POST':
        cursor = db.execute('INSERT INTO channels(name,owner_id) VALUES(?,?)', (body['name'],user['id']))
        return 201, {'id':cursor.lastrowid,'name':body['name'],'owner_id':user['id']}
    row = db.execute('SELECT * FROM channels WHERE id=?', (int(match[1]),)).fetchone()
    if not row: raise Failure(404, 'Channel not found')
    if row['owner_id'] != user['id']: raise Failure(403, 'Owner required')
    db.execute('UPDATE channels SET name=? WHERE id=?', (body['name'],row['id']))
    return 200, dict(row) | {'name':body['name']}


def authenticated(db: sqlite3.Connection, token: str) -> int:
    """Resolve an active bearer token or reject the protected operation."""
    row = db.execute('SELECT user_id FROM sessions WHERE token=? AND expires>?',(token_hash(token),time.time())).fetchone() if token else None
    if not row: raise Failure(401,'Authentication required')
    return row['user_id']


def owned_channel(db: sqlite3.Connection, channel_id: int, token: str) -> None:
    """Require the current user to own an existing channel before mutation."""
    user_id = authenticated(db,token)
    row = db.execute('SELECT owner_id FROM channels WHERE id=?',(channel_id,)).fetchone()
    if not row: raise Failure(404,'Channel not found')
    if row['owner_id'] != user_id: raise Failure(403,'Owner required')


def video_json(row: sqlite3.Row) -> dict:
    """Expose structured metadata and only publish media URLs for ready videos."""
    result = dict(row)
    result['metadata'] = json.loads(result['metadata'])
    result['media_url'] = '/api/videos/'+row['id']+'/media' if row['status']=='ready' else None
    result['thumbnail_url'] = '/api/videos/'+row['id']+'/thumbnail' if row['status']=='ready' else None
    return result


def extended(db: sqlite3.Connection, method: str, path: str, body: dict, token: str, server: ThreadingHTTPServer) -> tuple | None:
    """Route channel listings, public pages, uploads, and owner-controlled media."""
    page = re.fullmatch(r'/channels/([1-9][0-9]*)',path)
    if page and method=='GET':
        row = db.execute('SELECT * FROM channels WHERE id=?',(int(page[1]),)).fetchone()
        if not row: raise Failure(404,'Channel not found')
        items = db.execute('SELECT title FROM videos WHERE channel_id=?',(row['id'],)).fetchall()
        markup = '<!doctype html><meta charset="utf-8"><h1>'+html.escape(row['name'])+'</h1><ul>'+''.join('<li>'+html.escape(v['title'])+'</li>' for v in items)+'</ul>'
        return 200, ('text/html; charset=utf-8',markup.encode())
    channel = re.fullmatch(r'/api/channels/([1-9][0-9]*)/(videos|lives)',path)
    if channel:
        cid, kind = int(channel[1]),channel[2]
        if method=='GET':
            if not db.execute('SELECT id FROM channels WHERE id=?',(cid,)).fetchone(): raise Failure(404,'Channel not found')
            rows = db.execute('SELECT * FROM '+kind+' WHERE channel_id=? ORDER BY id',(cid,)).fetchall()
            return 200, {'data':[video_json(r) if kind=='videos' else dict(r) for r in rows]}
        if method=='POST':
            owned_channel(db,cid,token)
            fields(body,{'title','data_base64'} if kind=='videos' else {'title'})
            if not body['title'].strip() or len(body['title'])>200: raise Failure(400,'Invalid title')
            if kind=='lives':
                cursor=db.execute('INSERT INTO lives(channel_id,title) VALUES(?,?)',(cid,body['title']))
                return 201, {'id':cursor.lastrowid,'channel_id':cid,'title':body['title']}
            try: raw=base64.b64decode(body['data_base64'],validate=True)
            except (ValueError,binascii.Error): raise Failure(400,'Invalid base64')
            if not raw: raise Failure(400,'Empty upload')
            vid=uuid.uuid4().hex
            directory=server.media_root/vid
            directory.mkdir()
            (directory/'source').write_bytes(raw)
            db.execute('INSERT INTO videos VALUES(?,?,?,?,?,?)',(vid,cid,body['title'],'queued','{}',''))
            db.commit()
            server.pool.submit(process_video,server.db_path,directory,vid)
            return 202, {'id':vid,'channel_id':cid,'title':body['title'],'status':'queued'}
    video=re.fullmatch(r'/api/videos/([a-f0-9]{32})(?:/(media|thumbnail))?',path)
    if video:
        row=db.execute('SELECT * FROM videos WHERE id=?',(video[1],)).fetchone()
        if not row: raise Failure(404,'Video not found')
        if method=='GET':
            if not video[2]: return 200,video_json(row)
            if row['status']!='ready': raise Failure(404,'Media not ready')
            filename,ctype=('video.mp4','video/mp4') if video[2]=='media' else ('thumbnail.jpg','image/jpeg')
            return 200,(ctype,(server.media_root/video[1]/filename).read_bytes())
        if video[2]: raise Failure(404,'Not found')
        if method in ('PATCH','DELETE'):
            owned_channel(db,row['channel_id'],token)
            if method=='DELETE':
                db.execute('DELETE FROM videos WHERE id=?',(row['id'],))
                return 204,{}
            fields(body,{'title'})
            if not body['title'].strip() or len(body['title'])>200: raise Failure(400,'Invalid title')
            db.execute('UPDATE videos SET title=? WHERE id=?',(body['title'],row['id']))
            return 200,video_json(db.execute('SELECT * FROM videos WHERE id=?',(row['id'],)).fetchone())
    return None


class Handler(BaseHTTPRequestHandler):
    """Bounded JSON HTTP adapter with one database connection per request."""
    def handle_request(self) -> None:
        """Parse input, commit successful operations, and render a JSON response."""
        try:
            length = int(self.headers.get('Content-Length','0'))
            if not 0 <= length <= 32*1024*1024: raise Failure(400,'Invalid body length')
            body = json.loads(self.rfile.read(length)) if length else {}
            if not isinstance(body,dict): raise Failure(400,'Expected JSON object')
            auth = self.headers.get('Authorization','')
            token = auth[7:] if auth.startswith('Bearer ') else ''
            with sqlite3.connect(self.server.db_path, timeout=20) as db:
                db.row_factory = sqlite3.Row
                extra = extended(db,self.command,self.path,body,token,self.server)
                status, result = extra if extra is not None else dispatch(db,self.command,self.path,body,token)
        except (ValueError, UnicodeError): status,result = 400, {'error':'Malformed JSON or length'}
        except Failure as exc: status,result = exc.status, {'error':exc.message}
        content_type = 'application/json'
        if isinstance(result, tuple):
            content_type, data = result
        else:
            data = json.dumps(result).encode() if status != 204 else b''
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.end_headers()
        self.wfile.write(data)
    do_GET = do_POST = do_PATCH = do_DELETE = handle_request


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8080)
    parser.add_argument('--db',default='peertube.sqlite3')
    args = parser.parse_args()
    with sqlite3.connect(args.db) as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, salt TEXT NOT NULL, hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id INTEGER NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,name TEXT NOT NULL,owner_id INTEGER NOT NULL);''')
    initialize(args.db)
    server = ThreadingHTTPServer(('127.0.0.1',args.port), Handler)
    server.db_path = args.db
    server.media_root = Path(args.db).resolve().with_suffix('.media')
    server.media_root.mkdir(exist_ok=True)
    server.pool = ThreadPoolExecutor(max_workers=2)
    server.serve_forever()
