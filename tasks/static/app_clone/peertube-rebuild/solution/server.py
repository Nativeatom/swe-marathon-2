"""Offline authentication service using Python's standard library and SQLite."""
import argparse
import base64
import shutil
import socket
import signal
from urllib.parse import urlsplit, parse_qs
import binascii
import html
import os
import uuid
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from media import initialize, process_video
import live
import browser_live
import replay
import rtmp
import json
import re
import secrets
import sqlite3
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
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


def subscriptions(db: sqlite3.Connection, method: str, path: str, body: dict, token: str, viewers) -> tuple[int, dict] | None:
    """List or change the authenticated user's local channel subscriptions.

    Follow and unfollow are idempotent and use the authenticated user as the
    follower. Return None for unrelated routes. Subscription membership does
    not modify channel ownership or video visibility.
    """
    if method == 'GET' and path == '/api/me/channels':
        rows = db.execute('SELECT id,name,owner_id FROM channels WHERE owner_id=? ORDER BY id',
                          (authenticated(db, token),))
        return 200, {'data': [dict(row) for row in rows]}
    followers = re.fullmatch(r'/api/channels/([1-9][0-9]*)/followers', path)
    if method == 'GET' and followers:
        channel_id = int(followers[1])
        owned_channel(db, channel_id, token)
        rows = db.execute('''SELECT users.id,users.username FROM subscriptions
            JOIN users ON users.id=subscriptions.user_id
            WHERE subscriptions.channel_id=? ORDER BY users.username,users.id''', (channel_id,))
        return 200, {'data': [dict(row) for row in rows]}
    if method == 'GET' and path == '/api/me/following':
        user_id = authenticated(db, token)
        rows = db.execute('''SELECT channels.id, channels.name, channels.owner_id, users.username AS owner_username
            FROM subscriptions JOIN channels ON channels.id=subscriptions.channel_id
            JOIN users ON users.id=channels.owner_id
            WHERE subscriptions.user_id=? ORDER BY channels.id''', (user_id,)).fetchall()
        return 200, {'data': [dict(row) for row in rows]}
    match = re.fullmatch(r'/api/channels/([1-9][0-9]*)/follow', path)
    if not match or method not in ('PUT', 'DELETE'):
        return None
    user_id = authenticated(db, token)
    fields(body, set())
    channel_id = int(match[1])
    channel = db.execute('SELECT owner_id FROM channels WHERE id=?', (channel_id,)).fetchone()
    if channel is None:
        raise Failure(404, 'Channel not found')
    if method == 'PUT':
        if channel['owner_id'] == user_id:
            raise Failure(400, 'Cannot follow your own channel')
        db.execute('INSERT OR IGNORE INTO subscriptions(user_id, channel_id) VALUES(?,?)', (user_id, channel_id))
        return 200, {'channel_id': channel_id, 'following': True}
    db.execute('DELETE FROM subscriptions WHERE user_id=? AND channel_id=?', (user_id, channel_id))
    rooms = db.execute("SELECT id FROM lives WHERE channel_id=? AND audience='followers' AND status='active'",
                       (channel_id,)).fetchall()
    db.commit()
    viewers.remove_follower([row['id'] for row in rooms], user_id)
    return 204, {}


def video_json(row: sqlite3.Row) -> dict:
    """Expose structured metadata and only publish media URLs for ready videos."""
    result = dict(row)
    if result.get('source_live_id') is None:
        result.pop('source_live_id', None)
        result.pop('source_session_id', None)
    result['metadata'] = json.loads(result['metadata'])
    result['privacy'] = row['privacy'] if 'privacy' in row.keys() else 'public'
    result['media_url'] = '/api/videos/'+row['id']+'/media' if row['status']=='ready' else None
    result['thumbnail_url'] = '/api/videos/'+row['id']+'/thumbnail' if row['status']=='ready' else None
    return result


def can_view(db: sqlite3.Connection,row: sqlite3.Row,token: str) -> bool:
    """Allow anonymous access to public videos and owner access to private videos."""
    if row['privacy']=='public': return True
    if not token: return False
    user=db.execute('SELECT user_id FROM sessions WHERE token=? AND expires>?',(token_hash(token),time.time())).fetchone()
    owner=db.execute('SELECT owner_id FROM channels WHERE id=?',(row['channel_id'],)).fetchone()
    return bool(user and owner and user['user_id']==owner['owner_id'])


def video_interactions(db: sqlite3.Connection, method: str, path: str, body: dict, token: str) -> tuple | None:
    """Manage comments and one rating per account on a visible ready video."""
    match = re.fullmatch(r'/api/videos/([a-f0-9]{32})/(interactions|comments(?:/([1-9][0-9]{0,17}))?|rate)', path)
    if not match:
        return None
    video_id, action, comment_id = match.groups()
    if method != 'GET':
        # Serialize visibility/ownership checks with mutations, including deletion.
        db.execute('BEGIN IMMEDIATE')
    else:
        db.execute('BEGIN')
    video = db.execute('SELECT videos.*, channels.owner_id FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.id=?', (video_id,)).fetchone()
    if not video or not can_view(db, video, token) or video['status'] != 'ready':
        raise Failure(404, 'Video not found')
    user_id = authenticated(db, token) if token or method != 'GET' else None

    if action == 'interactions' and method == 'GET':
        comments = db.execute('''SELECT video_comments.id, video_comments.user_id, users.username,
            video_comments.parent_id, video_comments.body, video_comments.created_at
            FROM video_comments JOIN users ON users.id=video_comments.user_id
            WHERE video_id=? ORDER BY video_comments.id''', (video_id,)).fetchall()
        ratings = {row['rating']: row['count'] for row in db.execute(
            'SELECT rating, COUNT(*) AS count FROM video_ratings WHERE video_id=? GROUP BY rating', (video_id,))}
        own = db.execute('SELECT rating FROM video_ratings WHERE video_id=? AND user_id=?', (video_id, user_id)).fetchone()
        return 200, {'comments': [dict(row) | {'can_delete': user_id in (row['user_id'], video['owner_id'])} for row in comments],
                     'upvotes': ratings.get('like', 0), 'downvotes': ratings.get('dislike', 0),
                     'rating': own['rating'] if own else None}
    if action == 'comments' and method == 'POST':
        if set(body) not in ({'text'}, {'text', 'parent_id'}) or not isinstance(body['text'], str):
            raise Failure(400, 'Invalid comment fields')
        text = body['text'].strip()
        if not text or len(text) > 1000:
            raise Failure(400, 'Comment must contain 1–1000 characters')
        parent_id = body.get('parent_id')
        if 'parent_id' in body and (type(parent_id) is not int or not 0 < parent_id < 10**18):
            raise Failure(400, 'Invalid parent comment')
        if parent_id is not None and not db.execute(
            'SELECT id FROM video_comments WHERE id=? AND video_id=? AND parent_id IS NULL', (parent_id, video_id)).fetchone():
            raise Failure(404, 'Comment thread not found')
        created_at = time.time()
        cursor = db.execute('INSERT INTO video_comments(video_id,user_id,parent_id,body,created_at) VALUES(?,?,?,?,?)',
                            (video_id, user_id, parent_id, text, created_at))
        username = db.execute('SELECT username FROM users WHERE id=?', (user_id,)).fetchone()['username']
        return 201, {'id': cursor.lastrowid, 'user_id': user_id, 'username': username, 'parent_id': parent_id,
                     'body': text, 'created_at': created_at, 'can_delete': True}
    if comment_id and method == 'DELETE':
        fields(body, set())
        comment = db.execute('SELECT user_id FROM video_comments WHERE id=? AND video_id=?', (int(comment_id), video_id)).fetchone()
        if not comment:
            raise Failure(404, 'Comment not found')
        if user_id not in (comment['user_id'], video['owner_id']):
            raise Failure(403, 'Comment author or video owner required')
        db.execute('DELETE FROM video_comments WHERE id=?', (int(comment_id),))
        return 204, {}
    if action == 'rate' and method == 'PUT':
        fields(body, {'rating'})
        if body['rating'] not in ('like', 'dislike'):
            raise Failure(400, 'Invalid rating')
        db.execute('''INSERT INTO video_ratings(video_id,user_id,rating) VALUES(?,?,?)
            ON CONFLICT(video_id,user_id) DO UPDATE SET rating=excluded.rating''', (video_id, user_id, body['rating']))
        return 204, {}
    if action == 'rate' and method == 'DELETE':
        fields(body, set())
        db.execute('DELETE FROM video_ratings WHERE video_id=? AND user_id=?', (video_id, user_id))
        return 204, {}
    raise Failure(404, 'Not found')


def watch_page(video: dict,ready: bool) -> str:
    """Render a browser-native HTML5 player and visible video metadata."""
    title=html.escape(video['title'])
    if not ready: return '<!doctype html><meta charset="utf-8"><h1>'+title+'</h1><p>Processing: '+html.escape(video['status'])+'</p>'
    return '<!doctype html><meta charset="utf-8"><title>'+title+'</title><h1>'+title+'</h1><p>Duration: <span id="duration">'+str(video['metadata']['duration'])+'</span> seconds · '+str(video['metadata']['width'])+'×'+str(video['metadata']['height'])+'</p><video id="player" controls preload="metadata" src="/api/videos/'+video['id']+'/media"></video>'


class ReplayPlayback:
    """Let native video controls request ranges without exposing an account token."""
    def __init__(self):
        self.tickets = {}
        self.lock = threading.Lock()

    def issue(self, video_id, token):
        ticket = secrets.token_urlsafe(32)
        proof = secrets.token_urlsafe(32)
        now = time.time()
        with self.lock:
            self.tickets = {key: value for key, value in self.tickets.items() if value[2] > now}
            self.tickets[ticket] = (video_id, token_hash(token), now + 3600, proof)
        return f'/api/videos/{video_id}/media?playback={ticket}', proof

    def authorized(self, db, video, ticket, proof):
        with self.lock:
            grant = self.tickets.get(ticket)
        if not grant or grant[0] != video['id'] or grant[2] <= time.time() or not secrets.compare_digest(grant[3], proof):
            return False
        return bool(db.execute('SELECT 1 FROM sessions WHERE token=? AND user_id=? AND expires>?',
                               (grant[1], video['owner_id'], time.time())).fetchone())


def extended(db: sqlite3.Connection, method: str, path: str, body: dict, token: str, server: ThreadingHTTPServer, proof='') -> tuple | None:
    """Route channel listings, public pages, uploads, and owner-controlled media."""
    subscription_result = subscriptions(db, method, path, body, token, server.viewers)
    if subscription_result is not None:
        return subscription_result
    ui_files = {
        '/': ('index.html', 'text/html; charset=utf-8'),
        '/app': ('index.html', 'text/html; charset=utf-8'),
        '/lives': ('index.html', 'text/html; charset=utf-8'),
        '/app/app.css': ('app.css', 'text/css; charset=utf-8'),
        '/app/app.js': ('app.js', 'text/javascript; charset=utf-8'),
    }
    if method == 'GET' and re.fullmatch(r'/live/[1-9][0-9]*', path):
        live.resource(db, int(path.rsplit('/', 1)[1]))
        return 200, ('text/html; charset=utf-8', (Path(__file__).parent / 'ui' / 'index.html').read_bytes())
    profile = re.fullmatch(r'/(api/)?users/([1-9][0-9]{0,17})', path)
    if method == 'GET' and profile:
        user = db.execute('SELECT id,username FROM users WHERE id=?', (int(profile[2]),)).fetchone()
        if not user:
            raise Failure(404, 'User not found')
        if not profile[1]:
            return 200, ('text/html; charset=utf-8', (Path(__file__).parent / 'ui' / 'index.html').read_bytes())
        channels = db.execute('SELECT id,name FROM channels WHERE owner_id=? ORDER BY id', (user['id'],))
        return 200, dict(user) | {'channels': [dict(channel) for channel in channels]}
    ui_files['/app/live.js'] = ('live.js', 'text/javascript; charset=utf-8')
    ui_files['/app/broadcast.js'] = ('broadcast.js', 'text/javascript; charset=utf-8')
    if method == 'GET' and re.fullmatch(r'/app\?view=(broadcast|following|followers)', path):
        path = '/app'
    if method == 'GET' and path in ui_files:
        filename, content_type = ui_files[path]
        return 200, (content_type, (Path(__file__).parent / 'ui' / filename).read_bytes())
    live_result = live.routes(db, method, path, body, token, server.media_root / 'live', authenticated,
                              server.rtmp_gateway.port if server.rtmp_gateway else None, server.viewers)
    if live_result is not None:
        if method == 'POST' and path.endswith('/finish') and live_result[1].get('status') == 'completed':
            db.commit()
            replay.schedule(server, path.split('/')[-2])
        return live_result
    interaction_result = video_interactions(db, method, path, body, token)
    if interaction_result is not None:
        return interaction_result
    watch = re.fullmatch(r'/videos/([a-f0-9]{32})',path)
    if watch and method=='GET':
        row=db.execute('SELECT videos.*,channels.owner_id FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.id=?',(watch[1],)).fetchone()
        if not row: raise Failure(404,'Video not found')
        if not can_view(db,row,token): raise Failure(404,'Video not found')
        video=video_json(row)
        if row['status']!='ready': return 200, ('text/html; charset=utf-8',watch_page(video,ready=False).encode())
        return 200, ('text/html; charset=utf-8',watch_page(video,ready=True).encode())
    page = re.fullmatch(r'/channels/([1-9][0-9]*)',path)
    if page and method=='GET':
        row = db.execute('SELECT * FROM channels WHERE id=?',(int(page[1]),)).fetchone()
        if not row: raise Failure(404,'Channel not found')
        viewer = authenticated(db, token) if token else None
        items = db.execute(
            "SELECT title FROM videos WHERE channel_id=? AND (privacy='public' OR ?=?)",
            (row['id'], viewer, row['owner_id']),
        ).fetchall()
        markup = '<!doctype html><meta charset="utf-8"><h1>'+html.escape(row['name'])+'</h1><ul>'+''.join('<li>'+html.escape(v['title'])+'</li>' for v in items)+'</ul>'
        return 200, ('text/html; charset=utf-8',markup.encode())
    channel = re.fullmatch(r'/api/channels/([1-9][0-9]*)/(videos|lives)',path)
    if channel:
        cid, kind = int(channel[1]),channel[2]
        if method=='GET':
            if not db.execute('SELECT id FROM channels WHERE id=?',(cid,)).fetchone(): raise Failure(404,'Channel not found')
            if kind == 'lives':
                return 200, {'data':live.listing(db,cid,authenticated(db,token) if token else None)}
            rows = db.execute('SELECT videos.*,channels.owner_id FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.channel_id=? ORDER BY videos.id',(cid,)).fetchall()
            viewer=authenticated(db,token) if token else None
            return 200, {'data':[video_json(row) for row in rows if row['privacy']=='public' or row['owner_id'] == viewer]}
        if method=='POST':
            owned_channel(db,cid,token)
            if kind == 'lives':
                fields({key: value for key, value in body.items() if key != 'permanent'},
                       {'title'} | ({'audience'} if 'audience' in body else set()))
            else:
                fields(body, {'title','data_base64'})
            if not body['title'].strip() or len(body['title'])>200: raise Failure(400,'Invalid title')
            if kind=='lives':
                return 201,live.create(db,cid,body['title'],body.get('audience','public'),body.get('permanent',False))
            try: raw=base64.b64decode(body['data_base64'],validate=True)
            except (ValueError,binascii.Error): raise Failure(400,'Invalid base64')
            if not raw: raise Failure(400,'Empty upload')
            vid=uuid.uuid4().hex
            directory=server.media_root/vid
            directory.mkdir()
            (directory/'source').write_bytes(raw)
            db.execute('INSERT INTO videos(id,channel_id,title,status,metadata,error,privacy) VALUES(?,?,?,?,?,?,?)',(vid,cid,body['title'],'queued','{}','','public'))
            db.commit()
            server.pool.submit(process_video,server.db_path,directory,vid)
            return 202, {'id':vid,'channel_id':cid,'title':body['title'],'status':'queued'}
    video=re.fullmatch(r'/api/videos/([a-f0-9]{32})(?:/(media|thumbnail|playback))?(?:\?playback=([A-Za-z0-9_-]{43}))?',path)
    if video:
        row=db.execute('SELECT videos.*,channels.owner_id FROM videos JOIN channels ON channels.id=videos.channel_id WHERE videos.id=?',(video[1],)).fetchone()
        if not row: raise Failure(404,'Video not found')
        if video[3] and (method != 'GET' or video[2] != 'media' or token):
            raise Failure(404,'Video not found')
        if method == 'POST' and video[2] == 'playback':
            fields(body, set())
            if not row['source_live_id'] or row['status'] != 'ready' or not can_view(db,row,token):
                raise Failure(404,'Video not found')
            url, secret = server.playback.issue(row['id'], token)
            return 200, {'media_url': url, 'proof': secret}
        if method=='GET':
            if video[2] == 'playback': raise Failure(404,'Video not found')
            allowed = server.playback.authorized(db, row, video[3], proof) if video[3] else can_view(db,row,token)
            if not allowed: raise Failure(404,'Video not found')
            if not video[2]: return 200,video_json(row)
            if row['status']!='ready': raise Failure(404,'Media not ready')
            filename,ctype=('video.mp4','video/mp4') if video[2]=='media' else ('thumbnail.jpg','image/jpeg')
            return 200,(ctype,server.media_root/video[1]/filename)
        if video[2]: raise Failure(404,'Not found')
        if method in ('PATCH','DELETE','PUT'):
            owned_channel(db,row['channel_id'],token)
            if method=='DELETE':
                db.execute('DELETE FROM videos WHERE id=?',(row['id'],))
                return 204,{}
            fields(body,{'title','privacy'} if method=='PUT' else {'title'})
            if method=='PUT':
                if body['privacy'] not in ('public','private'): raise Failure(400,'Invalid privacy')
                if row['source_live_id'] is not None and body['privacy'] != 'private':
                    raise Failure(403, 'Only the broadcaster can watch a replay')
                if not body['title'].strip() or len(body['title'])>200: raise Failure(400,'Invalid title')
                db.execute('UPDATE videos SET title=?,privacy=? WHERE id=?',(body['title'],body['privacy'],row['id']))
                row=db.execute('SELECT * FROM videos WHERE id=?',(row['id'],)).fetchone()
                return 200,video_json(row)
            if not body['title'].strip() or len(body['title'])>200: raise Failure(400,'Invalid title')
            db.execute('UPDATE videos SET title=? WHERE id=?',(body['title'],row['id']))
            return 200,video_json(db.execute('SELECT * FROM videos WHERE id=?',(row['id'],)).fetchone())
    return None


class Handler(BaseHTTPRequestHandler):
    """Bounded JSON HTTP adapter with one database connection per request."""
    protocol_version = 'HTTP/1.1'

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(30)

    def log_request(self, code='-', size='-') -> None:
        """Keep the private gateway callback path out of access logs."""
        if '?playback=' in self.path:
            self.log_message('Replay media %s', code)
        elif self.path.startswith('/internal/rtmp/'):
            self.log_message('RTMP notification %s', code)
        else:
            super().log_request(code, size)

    def handle_rtmp_callback(self) -> tuple:
        """Read the bounded, form-encoded notification from the RTMP gateway."""
        gateway = self.server.rtmp_gateway
        if gateway is None or self.command != 'POST':
            raise Failure(404, 'Not found')
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 < length <= 8192 or self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            raise Failure(400, 'Invalid callback body')
        self.connection.settimeout(3)
        body = self.rfile.read(length)
        if len(body) != length:
            raise Failure(400, 'Incomplete callback body')
        return gateway.callback(self.path, body)

    def handle_request(self) -> None:
        """Parse input, commit successful operations, and render a JSON response."""
        try:
            ingest_match = re.fullmatch(r'/api/lives/([1-9][0-9]*)/ingest/([a-f0-9]{32})/(init\.mp4|seg-[0-9]+\.m4s)', self.path)
            broadcast = re.fullmatch(r'/api/lives/([1-9][0-9]*)/browser/(start|[a-f0-9]{32}/(?:[0-9]+|finish))', self.path)
            if broadcast and self.command in ('PUT','POST'):
                status, result = self.browser_publish(broadcast)
            elif self.path.startswith('/internal/rtmp/'):
                status, result = self.handle_rtmp_callback()
            elif self.command == 'PUT' and ingest_match:
                status, result = self.ingest_live(ingest_match)
            else:
                status, result = self.handle_json()
        except (ValueError, UnicodeError):
            self.close_connection = True
            status,result = 400, {'error':'Malformed JSON or length'}
        except (Failure, live.LiveError) as exc:
            self.close_connection = True
            status,result = exc.status, {'error':exc.message}
        except socket.timeout:
            self.close_connection = True
            status,result = 408, {'error':'Request timed out'}
        if result is None:
            return
        self.send_result(status, result)

    def handle_json(self) -> tuple:
        """Route JSON requests and the existing large binary upload adapter."""
        if self.command == 'POST' and urlsplit(self.path).path.endswith('/upload'):
            self.stream_upload()
            return 202, None
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) > 1:
            raise Failure(400, 'Use a single Content-Length')
        length = int(self.headers.get('Content-Length','0'))
        if not 0 <= length <= 32*1024*1024: raise Failure(400,'Invalid body length')
        raw = self.rfile.read(length) if length else b''
        if len(raw) != length: raise Failure(400,'Incomplete JSON body')
        body = json.loads(raw) if raw else {}
        if not isinstance(body,dict): raise Failure(400,'Expected JSON object')
        auth = self.headers.get('Authorization','')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        with sqlite3.connect(self.server.db_path, timeout=20) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            proof = ''
            if '?playback=' in self.path:
                cookie = SimpleCookie(self.headers.get('Cookie', '')).get('replay')
                if cookie: proof = cookie.value
            extra = extended(db,self.command,self.path,body,token,self.server,proof)
            return extra if extra is not None else dispatch(db,self.command,self.path,body,token)

    def browser_publish(self, match: re.Match) -> tuple:
        """Authenticate each browser write before reading its bounded body."""
        live_id, action = int(match[1]), match[2]
        auth = self.headers.get('Authorization', '')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        with sqlite3.connect(self.server.db_path, timeout=20) as db:
            db.row_factory = sqlite3.Row
            user_id = authenticated(db, token)
            room = live.resource(db, live_id)
            if room['owner_id'] != user_id:
                raise Failure(403, 'Owner required')
            if action == 'start' and self.command == 'POST':
                return self.server.broadcasts.start(db, room)
        if action == 'start':
            raise Failure(400, 'Expected POST')
        session, part = action.split('/')
        if part == 'finish' and self.command == 'POST':
            return self.server.broadcasts.submit(live_id, session, None, None)
        if self.command != 'PUT' or part == 'finish':
            raise Failure(400, 'Expected PUT')
        if self.headers.get_content_type() != 'video/webm':
            raise Failure(415, 'Expected WebM media')
        data = self.read_live_bytes()
        return self.server.broadcasts.submit(live_id, session, int(part), data)

    def read_live_bytes(self) -> bytes:
        length = int(self.headers.get('Content-Length','0'))
        if not 0 < length <= live.MAX_SEGMENT or self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            raise Failure(400,'Expected bounded media with Content-Length')
        self.connection.settimeout(15)
        data = self.rfile.read(length)
        if len(data) != length:
            raise Failure(400,'Incomplete media segment')
        return data

    def ingest_live(self, match: re.Match) -> tuple:
        """Accept one bounded fragment after checking the publisher key and session."""
        auth = self.headers.get('Authorization','')
        key = auth[7:] if auth.startswith('Bearer ') else ''
        live_id = int(match[1])
        with sqlite3.connect(self.server.db_path, timeout=20) as db:
            db.row_factory = sqlite3.Row
            live.publisher_session(live.resource(db,live_id),key,match[2])
        data = self.read_live_bytes()
        with sqlite3.connect(self.server.db_path, timeout=20) as db:
            db.row_factory = sqlite3.Row
            return live.ingest(db,self.server.media_root/'live',live_id,match[2],match[3],key,data)

    def send_result(self, status: int, result: dict | tuple) -> None:
        """Render an API response or stream a media asset with a single range."""
        content_type = 'application/json'
        cookie = None
        if self.command == 'POST' and self.path.endswith('/playback') and status == 200:
            path = urlsplit(result['media_url']).path
            cookie = f"replay={result.pop('proof')}; Path={path}; Max-Age=3600; HttpOnly; SameSite=Strict"
        if isinstance(result, tuple):
            content_type, data = result
        else:
            data = json.dumps(result).encode() if status != 204 else b''
        if isinstance(data, Path):
            try:
                source = data.open('rb')
            except FileNotFoundError:
                self.send_result(404, {'error':'Media unavailable'})
                return
            with source:
                size=os.fstat(source.fileno()).st_size
                start,end=0,size-1
                range_header=self.headers.get('Range','')
                if range_header:
                    found=re.fullmatch(r'bytes=(\d*)-(\d*)',range_header)
                    if found and (found[1] or found[2]):
                        if found[1]: start=int(found[1]); end=min(int(found[2]) if found[2] else end,end)
                        elif found[2]: start=max(0,size-int(found[2]))
                    if not found or not (found[1] or found[2]) or start>end or start>=size:
                        self.send_response(416)
                        self.send_header('Content-Range',f'bytes */{size}')
                        self.send_header('Content-Length','0')
                        self.end_headers()
                        return
                    status=206
                source.seek(start)
                self.send_response(status)
                self.send_header('Content-Type',content_type)
                self.send_header('Accept-Ranges','bytes')
                self.send_header('Content-Length',str(end-start+1))
                if self.path.startswith(('/api/lives/', '/api/videos/')):
                    self.send_header('Cache-Control','no-store')
                if status==206:self.send_header('Content-Range',f'bytes {start}-{end}/{size}')
                self.end_headers()
                remaining=end-start+1
                while remaining:
                    chunk=source.read(min(1024*1024,remaining))
                    if not chunk:
                        self.close_connection=True
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError, socket.timeout):
                        self.close_connection=True
                        return
                    remaining-=len(chunk)
            return
        self.send_response(status)
        self.send_header('Content-Type',content_type)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        if cookie:
            self.send_header('Set-Cookie', cookie)
        if self.close_connection:
            self.send_header('Connection','close')
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection=True

    def stream_upload(self) -> None:
        """Authenticate before streaming a bounded binary body to a private staging file.

        Content-Length is required. Short transfers and socket timeouts remove
        staging data; only complete uploads become visible processing jobs.
        Persist the same video ID used by the response, media directory and worker.
        """
        parsed=urlsplit(self.path)
        match=re.fullmatch(r'/api/channels/([1-9][0-9]*)/upload',parsed.path)
        if not match: raise Failure(404,'Not found')
        params=parse_qs(parsed.query,keep_blank_values=True)
        if set(params)!={'title'} or len(params['title'])!=1: raise Failure(400,'Expected title query parameter')
        title=params['title'][0]
        if not title.strip() or len(title)>200: raise Failure(400,'Invalid title')
        if self.headers.get('Transfer-Encoding'): raise Failure(400,'Use Content-Length')
        lengths=self.headers.get_all('Content-Length',[])
        if len(lengths)!=1: raise Failure(411,'Content-Length required')
        length=int(lengths[0])
        if length<=0: raise Failure(400,'Empty upload')
        if length>16*1024**3: raise Failure(413,'Maximum upload is 16 GiB')
        if self.headers.get('Content-Type','').split(';')[0]!='application/octet-stream': raise Failure(415,'Expected application/octet-stream')
        auth=self.headers.get('Authorization','')
        token=auth[7:] if auth.startswith('Bearer ') else ''
        with sqlite3.connect(self.server.db_path,timeout=20) as db:
            db.row_factory=sqlite3.Row
            owned_channel(db,int(match[1]),token)
        vid=uuid.uuid4().hex
        directory=self.server.media_root/vid
        directory.mkdir()
        remaining=length
        self.connection.settimeout(60)
        try:
            with (directory/'source.part').open('wb') as target:
                while remaining:
                    chunk=self.rfile.read(min(1024*1024,remaining))
                    if not chunk: raise Failure(400,'Incomplete upload')
                    target.write(chunk)
                    remaining-=len(chunk)
            (directory/'source.part').rename(directory/'source')
            with sqlite3.connect(self.server.db_path,timeout=20) as db:
                db.execute('INSERT INTO videos(id,channel_id,title,status,metadata,error,privacy) VALUES(?,?,?,?,?,?,?)',(vid,int(match[1]),title,'queued','{}','','public'))
        except (OSError,Failure,sqlite3.Error):
            shutil.rmtree(directory,ignore_errors=True)
            raise Failure(400,'Upload interrupted or storage unavailable')
        self.server.pool.submit(process_video,self.server.db_path,directory,vid)
        data=json.dumps({'id':vid,'channel_id':int(match[1]),'title':title,'status':'queued'}).encode()
        self.send_response(202)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = handle_request


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8080)
    parser.add_argument('--db',default='peertube.sqlite3')
    parser.add_argument('--rtmp-port', type=int, help='Enable standard loopback RTMP ingestion')
    parser.add_argument('--nginx', default='nginx', help='nginx executable with dynamic RTMP module support')
    parser.add_argument('--rtmp-module', type=Path, default=Path('/usr/lib/nginx/modules/ngx_rtmp_module.so'))
    parser.add_argument('--rtmp-max-width', type=int, default=1280, help='Maximum output live video width')
    parser.add_argument('--rtmp-video-kbps', type=int, default=900, help='Nominal RTMP-to-browser video bitrate')

    args = parser.parse_args()
    with sqlite3.connect(args.db) as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, salt TEXT NOT NULL, hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,user_id INTEGER NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,name TEXT NOT NULL,owner_id INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS subscriptions(user_id INTEGER NOT NULL REFERENCES users(id),channel_id INTEGER NOT NULL REFERENCES channels(id),PRIMARY KEY(user_id,channel_id));''')
    initialize(args.db)
    with sqlite3.connect(args.db) as db:
        db.executescript("""CREATE TABLE IF NOT EXISTS video_comments(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id),
            parent_id INTEGER REFERENCES video_comments(id) ON DELETE CASCADE,
            body TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS video_comments_video ON video_comments(video_id,id);
        CREATE INDEX IF NOT EXISTS video_comments_parent ON video_comments(parent_id);
        CREATE TABLE IF NOT EXISTS video_ratings(
            video_id TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id),
            rating TEXT NOT NULL CHECK (rating IN ('like','dislike')),
            PRIMARY KEY(video_id,user_id));""")
    live.initialize(args.db)
    server = ThreadingHTTPServer(('127.0.0.1',args.port), Handler)
    server.db_path = args.db
    server.media_root = Path(args.db).resolve().with_suffix('.media')
    server.media_root.mkdir(exist_ok=True)
    server.pool = ThreadPoolExecutor(max_workers=2)
    replay.resume(server)
    server.viewers = live.Viewers()
    server.playback = ReplayPlayback()
    server.broadcasts = browser_live.Broadcasts(server)
    server.rtmp_gateway = None
    if args.rtmp_port is not None:
        if not 1 <= args.rtmp_port <= 65535:
            parser.error('RTMP port must be between 1 and 65535')
        if not 320 <= args.rtmp_max_width <= 1920 or args.rtmp_max_width % 2:
            parser.error('RTMP width must be even and between 320 and 1920')
        if not 200 <= args.rtmp_video_kbps <= 5000:
            parser.error('RTMP video bitrate must be between 200 and 5000 kbps')
        server.rtmp_gateway = rtmp.Gateway(server, args.rtmp_port, args.nginx, args.rtmp_module,
                                           args.rtmp_max_width, args.rtmp_video_kbps)

    def stop_service(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop_service)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.broadcasts.close()
        if server.rtmp_gateway is not None:
            server.rtmp_gateway.close()
        server.server_close()

