"""Persistent asynchronous CPU media processing; no external network input."""
import json
import sqlite3
import subprocess
from pathlib import Path


def initialize(db_path: str) -> None:
    """Create media tables and mark interrupted processing jobs failed on startup."""
    with sqlite3.connect(db_path) as db:
        db.executescript('''CREATE TABLE IF NOT EXISTS videos(id TEXT PRIMARY KEY,channel_id INTEGER,title TEXT,status TEXT,metadata TEXT,error TEXT);
        CREATE TABLE IF NOT EXISTS lives(id INTEGER PRIMARY KEY,channel_id INTEGER,title TEXT);''')
        columns={row[1] for row in db.execute('PRAGMA table_info(videos)')}
        if 'privacy' not in columns: db.execute("ALTER TABLE videos ADD COLUMN privacy TEXT NOT NULL DEFAULT 'public'")
        db.execute("UPDATE videos SET status='failed',error='Processing interrupted by restart' WHERE status IN ('queued','processing')")


def process_video(db_path: str, directory: Path, video_id: str) -> None:
    """Probe, transcode and thumbnail one upload, publishing readiness only on success."""
    def update(status: str, metadata: dict, error: str = '') -> None:
        """Persist job outcome if the video still exists."""
        with sqlite3.connect(db_path,timeout=20) as db:
            db.execute('UPDATE videos SET status=?,metadata=?,error=? WHERE id=?',(status,json.dumps(metadata),error,video_id))
    update('processing',{})
    try:
        probe = subprocess.run(['ffprobe','-v','error','-protocol_whitelist','file,pipe','-show_streams','-show_format','-of','json',str(directory/'source')],capture_output=True,check=True,timeout=30)
        data = json.loads(probe.stdout)
        video = next(s for s in data['streams'] if s['codec_type']=='video')
        audio = next((s for s in data['streams'] if s['codec_type']=='audio'),None)
        metadata = {'duration':float(data['format']['duration']),'width':video['width'],'height':video['height'],'video_codec':video['codec_name'],'audio_codec':audio['codec_name'] if audio else None,'has_audio':bool(audio)}
        subprocess.run(['ffmpeg','-v','error','-xerror','-y','-protocol_whitelist','file,pipe','-i',str(directory/'source'),'-map','0:v:0','-map','0:a:0?','-vf','scale=trunc(iw/2)*2:trunc(ih/2)*2','-c:v','libx264','-threads','4','-preset','ultrafast','-pix_fmt','yuv420p','-c:a','aac','-movflags','+faststart',str(directory/'video.mp4')],capture_output=True,check=True,timeout=14400)
        subprocess.run(['ffmpeg','-v','error','-y','-i',str(directory/'video.mp4'),'-frames:v','1','-threads','1',str(directory/'thumbnail.jpg')],capture_output=True,check=True,timeout=30)
        update('ready',metadata)
    except (subprocess.SubprocessError,ValueError,KeyError,StopIteration,OSError):
        update('failed',{},'Unsupported, corrupted, or unprocessable media')
