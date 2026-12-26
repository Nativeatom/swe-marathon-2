"""Local live resources, authenticated fragmented-MP4 ingest and viewer interactions."""
import hmac
import json
import re
import secrets
import sqlite3
import subprocess
import time
import threading
import replay
from pathlib import Path


class LiveError(Exception):
    """HTTP error with a public response message."""
    def __init__(self, status: int, message: str) -> None:
        self.status, self.message = status, message


class NoVideoSegment(LiveError):
    """A valid container with no video packets cannot enter the live window."""


TIMEOUT = 20  # seconds without publisher progress before marking a stream failed
WINDOW = 6    # complete segments available to a viewer
MAX_SEGMENT = 16 * 1024 * 1024


class Viewers:
    """Track active player instances in memory, including anonymous viewers."""
    TTL = 12

    def __init__(self):
        self.lock = threading.Lock()
        self.rooms = {}

    def remove_follower(self, room_ids, user_id):
        """Remove the departing account's tabs only from restricted rooms."""
        with self.lock:
            for room_id in room_ids:
                players = self.rooms.get(room_id, {})
                for key, (_, viewer, _) in list(players.items()):
                    if viewer == user_id:
                        del players[key]

    def update(self, room, method, body, viewer=None):
        if method == 'POST':
            if (set(body) != {'viewer_id', 'watching'} or not isinstance(body['viewer_id'], str)
                    or not re.fullmatch(r'[a-f0-9]{32}', body['viewer_id'])
                    or type(body['watching']) is not bool):
                raise LiveError(400, 'Invalid viewer heartbeat')
        elif method != 'GET':
            raise LiveError(404, 'Not found')
        with self.lock:
            now = time.monotonic()
            for live_id, players in list(self.rooms.items()):
                for viewer_id, (expires, _, _) in list(players.items()):
                    if expires <= now:
                        del players[viewer_id]
                if not players:
                    del self.rooms[live_id]
            live_id = room['id']
            if room['status'] != 'active':
                self.rooms.pop(live_id, None)
                return {'viewers': 0}
            players = self.rooms.get(live_id, {})
            for key, (_, _, session) in list(players.items()):
                if session != room['session_id']:
                    del players[key]
            if method == 'POST':
                if body['watching']:
                    players[body['viewer_id']] = (now + self.TTL, viewer, room['session_id'])
                    self.rooms[live_id] = players
                else:
                    players.pop(body['viewer_id'], None)
            return {'viewers': len(players)}


def initialize(db_path: str) -> None:
    """Migrate existing live records and invalidate publishers interrupted by restart."""
    with sqlite3.connect(db_path) as db:
        columns = {row[1] for row in db.execute('PRAGMA table_info(lives)')}
        for name, declaration in {
            'status': "TEXT NOT NULL DEFAULT 'offline'", 'ingest_key': 'TEXT',
            'session_id': 'TEXT', 'created_at': 'REAL', 'started_at': 'REAL',
            'last_activity': 'REAL', 'ended_at': 'REAL', 'error': 'TEXT',
            'ingest_protocol': "TEXT NOT NULL DEFAULT 'http'",
            'audience': "TEXT NOT NULL DEFAULT 'public'",
            'permanent': 'INTEGER NOT NULL DEFAULT 0',
        }.items():
            if name not in columns:
                db.execute(f'ALTER TABLE lives ADD COLUMN {name} {declaration}')
        for (live_id,) in db.execute('SELECT id FROM lives WHERE ingest_key IS NULL').fetchall():
            db.execute('UPDATE lives SET ingest_key=?,created_at=? WHERE id=?', (secrets.token_urlsafe(32), time.time(), live_id))
        db.execute("UPDATE lives SET status='failed',ended_at=?,error='Publisher interrupted by restart' WHERE status IN ('starting','active')", (time.time(),))
        db.executescript('''CREATE TABLE IF NOT EXISTS live_segments(
            live_id INTEGER NOT NULL, sequence INTEGER NOT NULL, start REAL NOT NULL,
            duration REAL NOT NULL, PRIMARY KEY(live_id,sequence));
        CREATE TABLE IF NOT EXISTS live_comments(id INTEGER PRIMARY KEY,live_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,body TEXT NOT NULL,created_at REAL NOT NULL,stream_time REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS live_votes(live_id INTEGER NOT NULL,user_id INTEGER NOT NULL,
            PRIMARY KEY(live_id,user_id));''')
        replay.initialize(db)
        db.execute("UPDATE lives SET status='offline',started_at=NULL,last_activity=NULL WHERE permanent=1 AND status='failed'")
        if 'session_id' not in {col[1] for col in db.execute('PRAGMA table_info(live_comments)')}:
            db.execute('ALTER TABLE live_comments ADD COLUMN session_id TEXT')
            db.execute('UPDATE live_comments SET session_id=(SELECT session_id FROM lives WHERE id=live_id)')
            db.execute('ALTER TABLE live_votes RENAME TO previous_votes')
            db.execute('''CREATE TABLE live_votes(live_id INTEGER NOT NULL,user_id INTEGER NOT NULL,
                          session_id TEXT NOT NULL, PRIMARY KEY(session_id,user_id))''')
            db.execute('''INSERT INTO live_votes SELECT v.live_id,v.user_id,l.session_id
                          FROM previous_votes v JOIN lives l ON l.id=v.live_id WHERE l.session_id IS NOT NULL''')
            db.execute('DROP TABLE previous_votes')


def expire(db: sqlite3.Connection) -> None:
    """Mark interrupted or stalled publishers failed before reporting state."""
    now = time.time()
    expired = db.execute("UPDATE lives SET status='failed',ended_at=?,error='Publisher stopped sending media' WHERE status IN ('starting','active') AND last_activity<?", (now, now-TIMEOUT))
    if expired.rowcount:
        db.execute("""UPDATE live_recordings SET status='failed',session_status='failed',ended_at=?,error='Publisher timed out'
                      WHERE session_status IN ('starting','active') AND session_id IN
                      (SELECT session_id FROM lives WHERE status='failed')""", (now,))
        db.execute("UPDATE lives SET status='offline',started_at=NULL,last_activity=NULL WHERE permanent=1 AND status='failed'")


LIVE_QUERY = """SELECT lives.*, channels.owner_id, channels.name AS channel_name,
    users.username AS owner_username, recordings.status AS recording_status,
    videos.id AS replay_id FROM lives
    JOIN channels ON channels.id=lives.channel_id
    JOIN users ON users.id=channels.owner_id
    LEFT JOIN live_recordings recordings ON recordings.session_id=lives.session_id
    LEFT JOIN videos ON videos.id=recordings.video_id AND videos.status='ready'"""


def resource(db: sqlite3.Connection, live_id: int) -> sqlite3.Row:
    """Retrieve one live resource; expire stale active sessions first."""
    expire(db)
    row = db.execute(LIVE_QUERY + ' WHERE lives.id=?', (live_id,)).fetchone()
    if row is None:
        raise LiveError(404, 'Live stream not found')
    return row


def can_watch(db, row, viewer):
    """Resolve current channel membership for every protected media request."""
    return (row['audience'] == 'public' or viewer == row['owner_id'] or
            bool(viewer and db.execute('SELECT 1 FROM subscriptions WHERE user_id=? AND channel_id=?',
                                       (viewer, row['channel_id'])).fetchone()))


def public(row: sqlite3.Row, viewer=None) -> dict:
    """Expose metadata without publisher credentials or session secrets."""
    result = {name: row[name] for name in ('id','channel_id','title','owner_id','owner_username','channel_name','status','created_at','started_at','ended_at','error')}
    result['watch_url'] = f'/live/{row["id"]}'
    result['audience'] = row['audience']
    result['permanent'] = bool(row['permanent'])
    result['thumbnail_url'] = f'/api/lives/{row["id"]}/thumbnail' if row['started_at'] is not None else None
    if viewer == row['owner_id'] and row['status'] in ('completed', 'failed'):
        result['replay_status'] = row['recording_status']
        if row['replay_id']:
            result['replay_id'] = row['replay_id']
            result['replay_url'] = result['watch_url']
        elif row['recording_status'] == 'ready':
            result['replay_status'] = 'unavailable'
    return result


def create(db: sqlite3.Connection, channel_id: int, title: str, audience='public', permanent=False) -> dict:
    """Create an offline room with an independent random ingestion credential."""
    if audience not in ('public', 'followers'):
        raise LiveError(400, 'Expected public or followers audience')
    if type(permanent) is not bool:
        raise LiveError(400, 'Expected a boolean permanent flag')
    cursor = db.execute('INSERT INTO lives(channel_id,title,ingest_key,created_at,audience,permanent) VALUES(?,?,?,?,?,?)',
                        (channel_id,title,secrets.token_urlsafe(32),time.time(),audience,permanent))
    return public(resource(db,cursor.lastrowid))


def listing(db: sqlite3.Connection, channel_id: int | None = None, viewer=None) -> list[dict]:
    """List all rooms, or retain the original channel-scoped listing."""
    expire(db)
    if channel_id is None:
        rows = db.execute(LIVE_QUERY + " ORDER BY (lives.status='active') DESC, lives.id DESC")
    else:
        rows = db.execute(LIVE_QUERY + ' WHERE lives.channel_id=? ORDER BY lives.id', (channel_id,))
    return [public(row, viewer) for row in rows if can_watch(db, row, viewer)]


def history(db, room, viewer):
    """List each broadcast separately, exposing private recordings only to the owner."""
    rows = db.execute("""SELECT r.session_id,r.session_status AS status,r.started_at,r.ended_at,
                                r.status AS replay_status,v.id AS replay_id,r.duration
                         FROM live_recordings r LEFT JOIN videos v ON v.id=r.video_id
                         WHERE r.live_id=? ORDER BY r.rowid""", (room['id'],))
    sessions = []
    for index, row in enumerate(rows, 1):
        entry = {key: row[key] for key in ('session_id','status','started_at','ended_at')}
        entry['number'] = index
        if viewer == room['owner_id'] and row['ended_at'] is not None:
            entry['replay_status'] = row['replay_status']
            if row['replay_id']:
                entry.update(replay_id=row['replay_id'], duration=row['duration'])
            elif row['replay_status'] == 'ready':
                entry['replay_status'] = 'unavailable'
        sessions.append(entry)
    return {'data': sessions}


def thumbnail(db: sqlite3.Connection, root: Path, row: sqlite3.Row) -> tuple:
    """Cache one JPEG per room from published media, including older completed rooms."""
    if row['started_at'] is None:
        raise LiveError(404, 'No live thumbnail available')
    directory = root / str(row['id']) / row['session_id']
    image = directory / 'thumbnail.jpg'
    if image.exists() and row['last_activity'] - image.stat().st_mtime < WINDOW * 2:
        return 'image/jpeg', image
    segment = db.execute('SELECT MAX(sequence) FROM live_segments WHERE live_id=?', (row['id'],)).fetchone()[0]
    if segment is None:
        raise LiveError(404, 'No live thumbnail available')
    # Release the expiry transaction before decoding a frame.
    db.commit()
    try:
        data = (directory / 'init.mp4').read_bytes() + (directory / f'seg-{segment}.m4s').read_bytes()
        frame = subprocess.run([
            'ffmpeg', '-v', 'error', '-protocol_whitelist', 'pipe', '-f', 'mov', '-i', 'pipe:0',
            '-map', '0:v:0', '-vf', 'thumbnail=24,scale=480:-2', '-frames:v', '1',
            '-threads', '1', '-f', 'image2pipe', '-c:v', 'mjpeg', 'pipe:1'
        ], input=data, capture_output=True, check=True, timeout=5).stdout
        if frame:
            temporary = directory / f'.{secrets.token_hex(8)}.jpg'
            try:
                temporary.write_bytes(frame)
                temporary.replace(image)
            finally:
                temporary.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        # A decoder failure must not interrupt publication or remove the previous preview.
        pass
    if not image.is_file():
        raise LiveError(404, 'No live thumbnail available')
    return 'image/jpeg', image


def authorize_publisher(row: sqlite3.Row, key: str) -> None:
    """Verify the stream-specific ingestion key independently of account tokens."""
    if not key or not hmac.compare_digest(key, row['ingest_key']):
        raise LiveError(403, 'Invalid stream key')


def start(db: sqlite3.Connection, row: sqlite3.Row, key: str, protocol: str = 'http') -> tuple[int,dict]:
    """Reserve an offline room for exactly one publisher; it is not yet active."""
    authorize_publisher(row,key)
    if row['status'] != 'offline':
        raise LiveError(409, 'Stream already started or ended')
    session = secrets.token_hex(16)
    cursor=db.execute("""UPDATE lives SET status='starting',session_id=?,last_activity=?,error=NULL,
                       started_at=NULL,ended_at=NULL,ingest_protocol=? WHERE id=? AND status='offline'""",
                      (session,time.time(),protocol,row['id']))
    if cursor.rowcount != 1:
        raise LiveError(409, 'Stream already started or ended')
    db.execute('DELETE FROM live_segments WHERE live_id=?', (row['id'],))
    replay.reserve(db, row['id'], session, protocol)
    return 201, {'session_id':session,'status':'starting'}


def publisher_session(row: sqlite3.Row, key: str, session: str, protocol: str = 'http') -> None:
    """Require the reserved session and a valid key for every publication mutation."""
    authorize_publisher(row,key)
    if row['session_id'] != session or row['ingest_protocol'] != protocol or row['status'] not in ('starting','active'):
        raise LiveError(409,'Invalid or ended publisher session')


def codec_string(init: bytes) -> str:
    """Read the AVC configuration record to form the MediaSource codec string."""
    position = init.find(b'avcC')
    if position < 0 or position+8 > len(init) or b'ftyp' not in init or b'moov' not in init:
        raise LiveError(400,'Invalid H.264 initialization segment')
    codecs = 'avc1.'+init[position+5:position+8].hex()
    if b'mp4a' in init:
        codecs += ', mp4a.40.2'
    return codecs


def probe_segment(init: bytes, fragment: bytes) -> tuple[float,float]:
    """Verify a fragment contains actual video packets and derive its time interval."""
    if b'moof' not in fragment[:512] or b'mdat' not in fragment:
        raise LiveError(400,'Invalid fragmented MP4 media segment')
    try:
        result=subprocess.run(['ffprobe','-v','error','-f','mov','-select_streams','v:0','-show_packets','-show_entries','packet=pts_time,duration_time','-of','json','pipe:0'],input=init+fragment,capture_output=True,check=True,timeout=8)
        packets=json.loads(result.stdout)['packets']
        if not packets:
            raise NoVideoSegment(400, 'Unplayable media segment')
        times=[(float(p['pts_time']),float(p.get('duration_time',0))) for p in packets]
        beginning=min(t for t,_ in times)
        ending=max(t+d for t,d in times)
        if ending <= beginning or ending-beginning > 15:
            raise ValueError('Invalid fragment duration')
        return beginning,ending-beginning
    except (subprocess.SubprocessError,ValueError,KeyError,TypeError) as exc:
        raise LiveError(400,'Unplayable media segment') from exc


def ingest(db: sqlite3.Connection, root: Path, live_id: int, session: str, name: str, key: str, data: bytes, protocol: str = 'http') -> tuple[int,dict]:
    """Accept an init segment or the next valid media segment for a reserved room."""
    row=resource(db,live_id)
    publisher_session(row,key,session,protocol)
    directory=root/str(live_id)/session
    directory.mkdir(parents=True,exist_ok=True)
    init=directory/'init.mp4'
    if name=='init.mp4':
        if row['status']!='starting' or init.exists():
            raise LiveError(409,'Initialization segment already accepted')
        codec_string(data)
        init.write_bytes(data)
        db.execute('UPDATE lives SET last_activity=? WHERE id=?',(time.time(),live_id))
        return 201,{'status':'starting'}
    sequence=int(name.removeprefix('seg-').removesuffix('.m4s'))
    previous=db.execute('SELECT sequence,start,duration FROM live_segments WHERE live_id=? ORDER BY sequence DESC LIMIT 1',(live_id,)).fetchone()
    if not init.exists() or sequence != (previous['sequence']+1 if previous else 0):
        raise LiveError(409,'Expected initialization and the next segment in order')
    start_time,duration=probe_segment(init.read_bytes(),data)
    if previous and start_time < previous['start']+previous['duration']-0.15:
        raise LiveError(400,'Non-monotonic media timestamps')
    target=directory/name
    target.write_bytes(data)
    if protocol != 'rtmp':
        replay.capture(db, session, directory, sequence, start_time, duration)
    db.execute('INSERT INTO live_segments VALUES(?,?,?,?)',(live_id,sequence,start_time,duration))
    now=time.time()
    if sequence == 0:
        db.execute("UPDATE live_recordings SET session_status='active',started_at=? WHERE session_id=?", (now,session))
    db.execute("UPDATE lives SET status='active',started_at=COALESCE(started_at,?),last_activity=? WHERE id=?",(now,now,live_id))
    # Retain a grace period for in-flight downloads. Only playback_window is public.
    for old in db.execute('SELECT sequence FROM live_segments WHERE live_id=? AND sequence<?',(live_id,sequence-WINDOW*2)).fetchall():
        (directory/f'seg-{old[0]}.m4s').unlink(missing_ok=True)
    db.execute('DELETE FROM live_segments WHERE live_id=? AND sequence<?',(live_id,sequence-WINDOW*2))
    return 201,{'status':'active','sequence':sequence}


def finish_session(db: sqlite3.Connection, row: sqlite3.Row, key: str, session: str, success: bool,
           protocol: str = 'http', error: str = 'Publisher failed') -> str:
    """Finalize only the matching active reservation, preserving published metadata."""
    authorize_publisher(row,key)
    if success and row['session_id']==session and row['ingest_protocol']==protocol:
        if row['status']=='completed' or (row['permanent'] and row['status']=='offline' and row['ended_at'] and not row['error']):
            return 'completed'
    publisher_session(row,key,session,protocol)
    status='completed' if success and row['status']=='active' else 'failed'
    ended = time.time()
    db.execute('UPDATE lives SET status=?,ended_at=?,error=? WHERE id=?',
               ('offline' if row['permanent'] else status,ended,None if status=='completed' else error,row['id']))
    if row['permanent']:
        db.execute('UPDATE lives SET started_at=NULL,last_activity=NULL WHERE id=?', (row['id'],))
        db.execute('DELETE FROM live_segments WHERE live_id=?', (row['id'],))
    replay.finish(db, session, status=='completed', ended)
    return status


def playback_window(db: sqlite3.Connection, live_id: int) -> list[sqlite3.Row]:
    """Return the complete fragments available to new requests, oldest first."""
    return db.execute(
        'SELECT sequence,start,duration FROM live_segments WHERE live_id=? ORDER BY sequence DESC LIMIT ?',
        (live_id, WINDOW)
    ).fetchall()[::-1]


def manifest(db: sqlite3.Connection, root: Path, row: sqlite3.Row) -> dict:
    """Return a rolling, public playback window with absolute stream timestamps."""
    result={'status':row['status'],'segments':[],'live_edge':None,'codec':None,'init_url':None}
    if row['status']!='active':
        return result
    result['session_id'] = row['session_id']
    directory=root/str(row['id'])/row['session_id']
    init=directory/'init.mp4'
    if not init.is_file():
        raise LiveError(503,'Live media unavailable')
    prefix=f'/api/lives/{row["id"]}/media/{row["session_id"]}'
    segments = playback_window(db, row['id'])
    result['codec']=codec_string(init.read_bytes())
    result['init_url']=prefix+'/init.mp4'
    result['segments']=[dict(s)|{'url':prefix+f'/seg-{s["sequence"]}.m4s'} for s in segments]
    if segments:
        result['live_edge']=segments[-1]['start']+segments[-1]['duration']
    return result


def routes(db: sqlite3.Connection, method: str, path: str, body: dict, token: str, root: Path, authenticated, rtmp_port: int | None = None, viewers: Viewers | None = None) -> tuple | None:
    """Dispatch live metadata, lifecycle, media, and comment/vote endpoints."""
    if method == 'GET' and path == '/api/lives':
        return 200, {'data': listing(db, viewer=authenticated(db, token) if token else None)}
    match=re.fullmatch(r'/api/lives/([1-9][0-9]*)(?:/(.*))?',path)
    if not match:
        return None
    live_id=int(match[1]); action=match[2] or ''
    row=resource(db,live_id)
    # Ingestion uses a publisher key, independently of account authorization.
    if not action.startswith('ingest/'):
        viewer = authenticated(db, token) if token else None
        if not can_watch(db, row, viewer):
            raise LiveError(403, 'Follow this channel to watch this live stream')
    if action == 'viewers' and viewers is not None:
        return 200, viewers.update(row, method, body, viewer)
    if method=='GET' and action=='':
        result = public(row, viewer)
        if viewers is not None:
            result.update(viewers.update(row, 'GET', {}))
        return 200,result
    if method=='GET' and action=='thumbnail':
        return 200, thumbnail(db, root, row)
    if method=='GET' and action=='sessions':
        return 200, history(db, row, viewer)
    if method=='GET' and action=='credentials':
        if authenticated(db,token)!=row['owner_id']:
            raise LiveError(403,'Owner required')
        result={'stream_key':row['ingest_key'],'start_url':f'/api/lives/{live_id}/ingest/start'}
        if rtmp_port is not None:
            result.update(rtmp_url=f'rtmp://127.0.0.1:{rtmp_port}/live',
                          rtmp_stream_key=f'{live_id}-{row["ingest_key"]}')
        return 200,result
    if method=='POST' and action=='ingest/start':
        if body: raise LiveError(400,'Expected empty body')
        return start(db,row,token)
    finish=re.fullmatch(r'ingest/([a-f0-9]{32})/finish',action)
    if method=='POST' and finish:
        if set(body)!={'success'} or not isinstance(body['success'],bool):
            raise LiveError(400,'Expected a success boolean')
        return 200,{'status':finish_session(db,row,token,finish[1],body['success'])}
    if method=='GET' and action=='manifest':
        return 200,manifest(db,root,row)
    segment=re.fullmatch(r'media/([a-f0-9]{32})/(init\.mp4|seg-([0-9]+)\.m4s)',action)
    if method=='GET' and segment:
        if row['status']!='active' or row['session_id']!=segment[1]:
            raise LiveError(404,'Live media unavailable')
        if segment[3] is not None and not any(
            item['sequence'] == int(segment[3]) for item in playback_window(db, live_id)
        ):
            raise LiveError(404,'Live media unavailable')
        target=root/str(live_id)/segment[1]/segment[2]
        if not target.is_file(): raise LiveError(404,'Live media unavailable')
        return 200,('video/mp4',target)
    if method=='GET' and action=='interactions':
        session = row['session_id'] if row['status'] != 'offline' else None
        comments=db.execute('SELECT live_comments.id,users.username,body,created_at,stream_time FROM live_comments JOIN users ON users.id=live_comments.user_id WHERE live_comments.session_id=? ORDER BY live_comments.id',(session,)).fetchall()
        count=db.execute('SELECT COUNT(*) FROM live_votes WHERE session_id=?',(session,)).fetchone()[0]
        voted=bool(viewer and db.execute('SELECT 1 FROM live_votes WHERE session_id=? AND user_id=?',(session,viewer)).fetchone())
        return 200,{'comments':[dict(c) for c in comments],'upvotes':count,'upvoted':voted}
    if action=='comments' and method=='POST':
        viewer=authenticated(db,token)
        if set(body)!={'text'} or not isinstance(body['text'],str) or not 1<=len(body['text'].strip())<=1000:
            raise LiveError(400,'Comment must contain 1–1000 characters')
        edge=manifest(db,root,row)['live_edge']
        if edge is None: raise LiveError(409,'Live stream is not active')
        cursor=db.execute('INSERT INTO live_comments(live_id,user_id,body,created_at,stream_time,session_id) VALUES(?,?,?,?,?,?)',(live_id,viewer,body['text'].strip(),time.time(),edge,row['session_id']))
        return 201,{'id':cursor.lastrowid}
    if action=='upvote' and method in ('PUT','DELETE'):
        viewer=authenticated(db,token)
        if body: raise LiveError(400,'Expected empty body')
        if method=='PUT':
            if row['status']!='active': raise LiveError(409,'Live stream is not active')
            db.execute('INSERT OR IGNORE INTO live_votes(live_id,user_id,session_id) VALUES(?,?,?)',(live_id,viewer,row['session_id']))
        else: db.execute('DELETE FROM live_votes WHERE session_id=? AND user_id=?',(row['session_id'],viewer))
        return 200,{'upvotes':db.execute('SELECT COUNT(*) FROM live_votes WHERE session_id=?',(row['session_id'],)).fetchone()[0],'upvoted':method=='PUT'}
    raise LiveError(404,'Not found')
