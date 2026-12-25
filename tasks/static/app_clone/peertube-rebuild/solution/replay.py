"""Private live recording and restart-safe publication as a normal VOD."""
from itertools import chain
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess

DURATION_TOLERANCE = 0.5


def initialize(db):
    """Keep one recording per single-use room, even after replay deletion."""
    columns = {row[1] for row in db.execute('PRAGMA table_info(videos)')}
    if 'source_live_id' not in columns:
        db.execute('ALTER TABLE videos ADD COLUMN source_live_id INTEGER REFERENCES lives(id)')
    db.executescript("""
        CREATE UNIQUE INDEX IF NOT EXISTS one_replay_per_live ON videos(source_live_id)
            WHERE source_live_id IS NOT NULL;
        UPDATE videos SET privacy='private' WHERE source_live_id IS NOT NULL AND privacy!='private';
        CREATE TABLE IF NOT EXISTS live_recordings(
            live_id INTEGER PRIMARY KEY REFERENCES lives(id),
            session_id TEXT NOT NULL UNIQUE,
            video_id TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL,
            segment_count INTEGER NOT NULL DEFAULT 0,
            first_pts REAL,
            duration REAL,
            error TEXT
        );
        UPDATE live_recordings SET status='queued' WHERE status='processing';
        UPDATE live_recordings SET status='failed', error='Publication interrupted'
            WHERE status='recording' AND live_id IN (SELECT id FROM lives WHERE status='failed');
    """)


def reserve(db, live_id, session):
    db.execute("""INSERT INTO live_recordings(live_id,session_id,video_id,status)
                  VALUES(?,?,?,'recording')""", (live_id, session, secrets.token_hex(16)))


def capture(db, live_id, directory, sequence, start, duration):
    """Retain validated bytes before rolling-window eviction, without copying the stream."""
    record = db.execute('SELECT * FROM live_recordings WHERE live_id=?', (live_id,)).fetchone()
    if not record or record['status'] != 'recording':
        return
    archive = directory / 'recording'
    first = start if sequence == 0 else record['first_pts']
    try:
        if sequence != record['segment_count'] or (sequence and abs(start-first-record['duration']) > 0.25):
            raise ValueError('Recording has a gap')
        archive.mkdir(exist_ok=True)
        name = f'seg-{sequence}.m4s'
        # A transaction retry may leave a link from an uncommitted insert.
        (archive / name).unlink(missing_ok=True)
        (archive / name).hardlink_to(directory / name)
    except (OSError, ValueError):
        db.execute("UPDATE live_recordings SET status='failed',error='Cannot retain recording segment' WHERE live_id=?", (live_id,))
        return
    db.execute("""UPDATE live_recordings SET segment_count=?,first_pts=?,duration=?
                  WHERE live_id=?""", (sequence+1, first, start+duration-first, live_id))


def finish(db, live_id, success):
    db.execute("""UPDATE live_recordings SET status=?,error=?
                  WHERE live_id=? AND status='recording'""",
               ('queued' if success else 'failed', None if success else 'Publication failed', live_id))


def assemble(record, directory, destination):
    """Remux the complete ordered archive into a seekable MP4 without re-encoding."""
    destination.mkdir(exist_ok=True)
    source = destination / 'source'
    archive = directory / 'recording'
    if record['ingest_protocol'] == 'rtmp':
        shutil.copyfile(archive / 'source.flv', source)
        format_name = 'flv'
    else:
        format_name = 'mov'
        with source.open('wb') as out:
            fragments = (archive / f'seg-{i}.m4s' for i in range(record['segment_count']))
            for segment in chain([directory / 'init.mp4'], fragments):
                with segment.open('rb') as stream:
                    shutil.copyfileobj(stream, out, length=1024*1024)
    output = destination / 'video.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-y', '-protocol_whitelist', 'file',
                    '-f', format_name, '-i', str(source), '-map', '0:v:0', '-map', '0:a:0?',
                    '-c', 'copy', '-movflags', '+faststart', str(output)],
                   capture_output=True, check=True, timeout=14400)
    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format',
                            '-of', 'json', str(output)], capture_output=True, check=True, timeout=30)
    info = json.loads(probe.stdout)
    streams = {s['codec_type']: s for s in info['streams']}
    video = streams['video']
    audio = streams.get('audio')
    duration = float(info['format']['duration'])
    expected = record['duration']
    if format_name == 'flv':
        original = subprocess.run(['ffprobe', '-v', 'error', '-f', 'flv', '-show_format',
                                   '-of', 'json', str(source)], capture_output=True, check=True, timeout=30)
        expected = float(json.loads(original.stdout)['format']['duration'])
    if not abs(duration - expected) <= DURATION_TOLERANCE:
        raise ValueError('Recording duration differs from published media')
    if video['codec_name'] != 'h264' or (b'mp4a' in (directory/'init.mp4').read_bytes() and not audio):
        raise ValueError('Recording lost a media track')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(output), '-frames:v', '1',
                    '-threads', '1', str(destination/'thumbnail.jpg')], capture_output=True, check=True, timeout=30)
    return {'duration': duration, 'width': video['width'], 'height': video['height'],
            'video_codec': video['codec_name'], 'audio_codec': audio['codec_name'] if audio else None,
            'has_audio': bool(audio)}


def finalize(db_path, root, live_id):
    """Claim a durable job once and publish metadata only after both assets are ready."""
    with sqlite3.connect(db_path, timeout=20) as db:
        db.row_factory = sqlite3.Row
        claimed = db.execute("""UPDATE live_recordings SET status='processing'
                                WHERE live_id=? AND status='queued'""", (live_id,))
        if claimed.rowcount != 1:
            return
        record = db.execute("""SELECT r.*,l.channel_id,l.title,l.ingest_protocol FROM live_recordings r
                               JOIN lives l ON l.id=r.live_id WHERE r.live_id=?""", (live_id,)).fetchone()
    directory = root / 'live' / str(live_id) / record['session_id']
    destination = root / record['video_id']
    try:
        metadata = assemble(record, directory, destination)
        with sqlite3.connect(db_path, timeout=20) as db:
            db.execute("""INSERT INTO videos(id,channel_id,title,status,metadata,error,privacy,source_live_id)
                          VALUES(?,?,?,'ready',?,'','private',?)""",
                       (record['video_id'], record['channel_id'], (record['title'][:191]+' — Replay'),
                        json.dumps(metadata), live_id))
            db.execute("UPDATE live_recordings SET status='ready',duration=? WHERE live_id=?",
                       (metadata['duration'],live_id))
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, sqlite3.Error) as exc:
        with sqlite3.connect(db_path, timeout=20) as db:
            db.execute("UPDATE live_recordings SET status='failed', error=? WHERE live_id=?",
                       (f'Finalization failed: {type(exc).__name__}', live_id))
        return
    shutil.rmtree(directory / 'recording', ignore_errors=True)


def schedule(server, live_id):
    server.pool.submit(finalize, server.db_path, server.media_root, live_id)


def resume(server):
    with sqlite3.connect(server.db_path) as db:
        for (live_id,) in db.execute("SELECT live_id FROM live_recordings WHERE status='queued'"):
            schedule(server, live_id)
