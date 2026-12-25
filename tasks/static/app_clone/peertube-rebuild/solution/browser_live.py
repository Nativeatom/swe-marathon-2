"""Turn a browser's ordered MediaRecorder chunks into the existing live window."""
from pathlib import Path
from queue import Empty, Full, Queue
import sqlite3
import subprocess
import tempfile
import threading
import time

import live
import replay


class Broadcasts:
    def __init__(self, server):
        self.server = server
        self.lock = threading.Lock()
        self.jobs = {}

    def start(self, db, room):
        with self.lock:
            if len(self.jobs) >= 4:
                raise live.LiveError(503, 'Browser publisher capacity reached')
            key = room['ingest_key']
            status, result = live.start(db, room, key, 'browser')
            db.commit()
            job = Broadcast(self, room['id'], result['session_id'], key)
            self.jobs[room['id']] = job
            job.thread.start()
            return status, result

    def submit(self, live_id, session, sequence, data):
        with self.lock:
            job = self.jobs.get(live_id)
            if not job or job.session != session or job.finishing:
                raise live.LiveError(409, 'Invalid or ended broadcast')
            if sequence is not None and sequence != job.sequence:
                raise live.LiveError(409, 'Expected the next browser chunk')
            try:
                job.queue.put_nowait(data)
            except Full:
                raise live.LiveError(503, 'Publisher is sending too quickly')
            if data is None:
                job.finishing = True
            else:
                job.sequence += 1
            return 202, {'accepted': True}

    def close(self):
        with self.lock:
            jobs = list(self.jobs.values())
            for job in jobs:
                job.stop.set()
        for job in jobs:
            job.thread.join(timeout=5)


class Broadcast:
    def __init__(self, manager, live_id, session, key):
        self.manager = manager
        self.server = manager.server
        self.live_id = live_id
        self.session = session
        self.key = key
        self.queue = Queue(maxsize=6)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.sequence = 0
        self.published = 0
        self.finishing = False

    def publish(self, directory, ending):
        """Only admit complete fragments after FFmpeg's atomic file rename."""
        while True:
            segment = directory / f'seg-{self.published}.m4s'
            if not segment.exists():
                return
            with sqlite3.connect(self.server.db_path, timeout=20) as db:
                db.row_factory = sqlite3.Row
                root = self.server.media_root / 'live'
                if not self.published:
                    live.ingest(db, root, self.live_id, self.session, 'init.mp4',
                                self.key, (directory / 'init.mp4').read_bytes(), 'browser')
                try:
                    live.ingest(db, root, self.live_id, self.session, segment.name,
                                self.key, segment.read_bytes(), 'browser')
                except live.NoVideoSegment:
                    if not ending or not self.published:
                        raise
                    return
            segment.unlink()
            self.published += 1

    def encode(self, directory):
        command = [
            'ffmpeg', '-v', 'error', '-f', 'webm', '-analyzeduration', '1000000',
            '-i', 'pipe:0', '-map', '0:v:0', '-map', '0:a:0?',
            '-vf', 'scale=trunc(min(1280\\,iw)/2)*2:-2', '-r', '24',
            '-c:v', 'libx264', '-threads', '2', '-preset', 'veryfast', '-tune', 'zerolatency',
            '-pix_fmt', 'yuv420p', '-profile:v', 'main', '-g', '48', '-sc_threshold', '0',
            '-c:a', 'aac', '-b:a', '96k', '-f', 'hls', '-hls_time', '2',
            '-hls_list_size', '6', '-hls_segment_type', 'fmp4',
            '-hls_flags', 'independent_segments+temp_file', '-hls_fmp4_init_filename', 'init.mp4',
            '-hls_segment_filename', str(directory / 'seg-%d.m4s'), str(directory / 'playlist.m3u8'),
        ]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            last = time.monotonic()
            while not self.stop.is_set() and process.poll() is None:
                self.publish(directory, False)
                try:
                    data = self.queue.get(timeout=.1)
                except Empty:
                    if time.monotonic() - last >= live.TIMEOUT:
                        return False
                    continue
                if data is None:
                    process.stdin.close()
                    if process.wait(timeout=15) != 0:
                        return False
                    self.publish(directory, True)
                    return self.published > 0
                process.stdin.write(data)
                process.stdin.flush()
                last = time.monotonic()
            return False
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdin.close()

    def run(self):
        success = False
        try:
            with tempfile.TemporaryDirectory(prefix='browser-live-') as folder:
                success = self.encode(Path(folder))
        except (live.LiveError, OSError, sqlite3.Error, subprocess.SubprocessError):
            success = False
        finally:
            try:
                with sqlite3.connect(self.server.db_path, timeout=20) as db:
                    db.row_factory = sqlite3.Row
                    room = live.resource(db, self.live_id)
                    if room['status'] in ('starting', 'active'):
                        status = live.finish_session(db, room, self.key, self.session, success,
                                                     'browser', 'Browser publication interrupted')
                    else:
                        status = room['status']
                if status == 'completed':
                    replay.schedule(self.server, self.session)
            finally:
                with self.manager.lock:
                    if self.manager.jobs.get(self.live_id) is self:
                        self.manager.jobs.pop(self.live_id)
