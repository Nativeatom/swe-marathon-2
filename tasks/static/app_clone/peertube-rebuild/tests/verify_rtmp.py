"""Verify standard RTMP ingestion against the original Spring movie."""
import argparse
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

import verify as auth

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def publisher_command(source: Path, url: str, seconds: int, offset: int,
                      colors: tuple[str, str] | None = None, audio_only=False) -> list[str]:
    """Use a normal FFmpeg RTMP publisher; optional timed markers overlay real footage."""
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-re']
    if offset:
        command += ['-ss', str(offset)]
    command += ['-i', str(source), '-t', str(seconds)]
    if audio_only:
        command += ['-vn']
    else:
        filters = 'scale=960:-2,setpts=PTS-STARTPTS'
        if colors:
            filters += (f",drawbox=x=0:y=0:w=96:h=96:color={colors[0]}:t=fill:enable='lt(mod(t,24),12)'"
                        f",drawbox=x=0:y=0:w=96:h=96:color={colors[1]}:t=fill:enable='gte(mod(t,24),12)'")
        command += ['-map', '0:v:0', '-map', '0:a:0?', '-vf', filters, '-r', '24', '-c:v', 'libx264',
                    '-threads', '2', '-preset', 'veryfast', '-tune', 'zerolatency', '-pix_fmt', 'yuv420p',
                    '-g', '48', '-keyint_min', '48', '-sc_threshold', '0',
                    '-b:v', '1000k', '-maxrate', '1200k', '-bufsize', '2000k']
    return command + ['-c:a', 'aac', '-b:a', '96k', '-f', 'flv', url]


def wait_until(description, predicate, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.25)
    raise AssertionError(description)


def manifest(room):
    return auth.request('GET', f'/api/lives/{room}/manifest')[1]


def sample_fragment(data):
    """Decode a published fragment and read the marker's center from actual pixels."""
    fragment = data['segments'][-1]
    with urllib.request.urlopen(auth.base + data['init_url'], timeout=5) as response:
        init = response.read()
    with urllib.request.urlopen(auth.base + fragment['url'], timeout=5) as response:
        media = response.read()
    result = subprocess.run(
        ['ffmpeg', '-v', 'error', '-f', 'mov', '-i', 'pipe:0', '-frames:v', '1',
         '-vf', 'crop=16:16:32:32,scale=1:1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
        input=init + media, capture_output=True, check=True, timeout=8)
    assert len(result.stdout) == 3
    probe = json.loads(subprocess.run(
        ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', '-f', 'mov', 'pipe:0'],
        input=init + media, capture_output=True, check=True, timeout=8).stdout)
    return tuple(result.stdout), {stream['codec_type']: stream['codec_name'] for stream in probe['streams']}


def thumbnail_marker(room: dict) -> tuple[int, ...]:
    """Read the upper-left test marker from the public JPEG, independently of playback."""
    with urllib.request.urlopen(auth.base + room['thumbnail_url'], timeout=10) as response:
        assert response.headers.get_content_type() == 'image/jpeg'
        jpeg = response.read()
    result = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', 'pipe:0', '-frames:v', '1',
         '-vf', 'crop=16:16:16:16,scale=1:1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
        input=jpeg, capture_output=True, check=True, timeout=8)
    assert len(result.stdout) == 3
    return tuple(result.stdout)


def run(source: Path, nginx: Path, module: Path, max_width: int = 1280, video_kbps: int = 900) -> list[dict]:
    assert source.is_file(), source
    auth.results = []
    with tempfile.TemporaryDirectory() as temporary:
        temp = Path(temporary)
        auth.database = temp / 'state.sqlite3'
        auth.port, rtmp_port = free_port(), free_port()
        while rtmp_port == auth.port:
            rtmp_port = free_port()
        auth.base = f'http://127.0.0.1:{auth.port}'
        publishers = []
        with (temp / 'server.log').open('wb') as log:
            service = subprocess.Popen([
                sys.executable, str(ROOT / 'solution/server.py'), '--db', str(auth.database),
                '--port', str(auth.port), '--rtmp-port', str(rtmp_port),
                '--nginx', str(nginx), '--rtmp-module', str(module),
                '--rtmp-max-width', str(max_width), '--rtmp-video-kbps', str(video_kbps),
            ], stdout=log, stderr=log)
            try:
                def ready():
                    if service.poll() is not None:
                        raise RuntimeError('RTMP test service exited')
                    try:
                        return auth.request('GET', '/health')[0] == 200
                    except OSError:
                        return False
                wait_until('RTMP service did not become ready', ready, 12)
                tokens = {}
                channel_ids = {}
                for name in ('Alice', 'bob', 'Josh'):
                    credentials = {'username': name, 'password': 'rtmp-test-password'}
                    auth.expect(name+' registration', auth.request('POST', '/api/register', credentials)[0], 201)
                    tokens[name] = auth.request('POST', '/api/login', credentials)[1]['access_token']
                    channel_ids[name] = auth.request('POST', '/api/channels', {'name': name}, tokens[name])[1]['id']
                def create(owner, title):
                    return auth.request('POST', f'/api/channels/{channel_ids[owner]}/lives',
                                        {'title': title}, tokens[owner])[1]['id']
                def details(owner, room):
                    return auth.request('GET', f'/api/lives/{room}/credentials', token=tokens[owner])[1]
                def start(source_offset, dest, seconds=28, colors=None, audio_only=False):
                    process = subprocess.Popen(publisher_command(source, dest, seconds, source_offset, colors, audio_only),
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    publishers.append(process)
                    return process
                first = create('Alice', 'Spring RTMP A')
                second = create('Josh', 'Spring RTMP B')
                failed = create('Alice', 'Invalid media')
                a, b, invalid = (details(owner, room) for owner, room in
                                 [('Alice', first), ('Josh', second), ('Alice', failed)])
                auth.expect('owner receives standard RTMP server', a['rtmp_url'], f'rtmp://127.0.0.1:{rtmp_port}/live')
                auth.expect('distinct RTMP keys', a['rtmp_stream_key'] != b['rtmp_stream_key'], True)
                auth.expect('viewer cannot obtain RTMP credentials',
                            auth.request('GET', f'/api/lives/{first}/credentials', token=tokens['bob'])[0], 403)
                auth.expect('public metadata has no RTMP credentials',
                            bool({'rtmp_url','rtmp_stream_key','stream_key','ingest_key'} & auth.request('GET', f'/api/lives/{first}')[1].keys()), False)
                auth.expect('offline manifest empty', manifest(first)['segments'], [])
                bad = start(0, a['rtmp_url']+'/'+str(first)+'-'+'X'*43, seconds=3)
                bad.wait(timeout=12)
                auth.expect('invalid RTMP key rejected by FFmpeg', bad.returncode != 0, True)
                auth.expect('invalid RTMP key leaves room offline', manifest(first)['status'], 'offline')
                auth.expect('forged internal callback denied',
                            auth.request('POST', '/internal/rtmp/fake/publish', {'name':'fake'})[0], 404)
                first_process = start(0, a['rtmp_url']+'/'+a['rtmp_stream_key'], seconds=48,
                                      colors=('red','lime'))
                wait_until('first RTMP publisher never starting', lambda: manifest(first)['status'] in ('starting','active'))
                auth.expect('RTMP publish joins reserved lifecycle', manifest(first)['status'] in ('starting','active'), True)
                second_process = start(65, b['rtmp_url']+'/'+b['rtmp_stream_key'], seconds=38,
                                       colors=('blue','yellow'))
                active_a = wait_until('first RTMP stream not active', lambda: m if (m:=manifest(first))['status']=='active' else None)
                active_b = wait_until('second RTMP stream not active', lambda: m if (m:=manifest(second))['status']=='active' else None)
                auth.expect('both active before either publisher ends', first_process.poll() is None and second_process.poll() is None, True)
                rooms = {room['id']: room for room in auth.request('GET', '/api/lives')[1]['data']}
                auth.expect('RTMP directory associates each room with its owner',
                            [rooms[room]['owner_username'] for room in (first, second)], ['Alice', 'Josh'])
                auth.expect('RTMP directory includes correct channel names',
                            [rooms[room]['channel_name'] for room in (first, second)], ['Alice', 'Josh'])
                auth.expect('no publisher credentials in directory',
                            any({'ingest_key', 'stream_key', 'rtmp_stream_key', 'session_id'} & room.keys()
                                for room in rooms.values()), False)
                red, blue = (thumbnail_marker(rooms[room]) for room in (first, second))
                auth.expect('Alice thumbnail carries red marker', red[0]>170 and max(red[1:])<100, True)
                auth.expect('Josh thumbnail carries blue marker', blue[2]>170 and max(blue[:2])<100, True)
                colors_a, codecs_a = sample_fragment(active_a)
                colors_b, codecs_b = sample_fragment(active_b)
                auth.expect('first real video carries red marker', colors_a[0]>170 and colors_a[1]<100 and colors_a[2]<100, True)
                auth.expect('second independent real video carries blue marker', colors_b[2]>170 and colors_b[0]<100 and colors_b[1]<100, True)
                auth.expect('first stream browser codecs', codecs_a, {'video':'h264','audio':'aac'})
                auth.expect('second stream browser codecs', codecs_b, {'video':'h264','audio':'aac'})
                auth.expect('no cross-room segment access', auth.request('GET', active_a['segments'][0]['url'].replace(f'/lives/{first}/',f'/lives/{second}/'))[0], 404)
                auth.expect('future media is unavailable', auth.request('GET', active_a['segments'][-1]['url'].rsplit('/',1)[0]+'/seg-999999.m4s')[0], 404)
                auth.expect('whole video unavailable', auth.request('GET', active_a['segments'][-1]['url'].rsplit('/',1)[0]+'/video.mp4')[0], 404)
                auth.expect('manifest has at most six fragments', 0<len(active_a['segments'])<=6, True)
                auth.expect('active metadata has unknown end', auth.request('GET', f'/api/lives/{first}')[1]['ended_at'], None)
                auth.expect('RTMP and HTTP reservations are mutually exclusive', auth.request('POST',f'/api/lives/{first}/ingest/start',{},a['stream_key'])[0],409)
                session = active_a['init_url'].split('/')[-2]
                auth.expect('HTTP cannot finish RTMP session', auth.request('POST',f'/api/lives/{first}/ingest/{session}/finish',{'success':True},a['stream_key'])[0],409)
                duplicate = start(0, a['rtmp_url']+'/'+a['rtmp_stream_key'], seconds=3)
                duplicate.wait(timeout=12)
                auth.expect('duplicate RTMP publisher rejected', duplicate.returncode != 0, True)
                auth.expect('original remains active', manifest(first)['status'], 'active')
                auth.expect('second publisher still active', manifest(second)['status'], 'active')
                audio = start(0, invalid['rtmp_url']+'/'+invalid['rtmp_stream_key'], seconds=4, audio_only=True)
                audio.wait(timeout=12)
                wait_until('audio-only stream not terminal', lambda: manifest(failed)['status']=='failed', 10)
                auth.expect('invalid video does not become active', manifest(failed)['segments'], [])
                auth.expect('second publisher still running before disconnect', second_process.poll(), None)
                second_process.kill()
                second_process.wait(timeout=5)
                wait_until('disconnected publisher not terminal', lambda: manifest(second)['status'] in ('completed','failed'), 12)
                auth.expect('disconnection hides second room media', manifest(second)['segments'], [])
                auth.expect('first room lives independently', manifest(first)['status'], 'active')
                next_a = wait_until('real-time marker did not advance', lambda: m if (m:=manifest(first))['segments'] and 12 <= m['segments'][-1]['start'] % 24 < 23 else None, 28)
                next_color, _ = sample_fragment(next_a)
                auth.expect('later marker decoded from same real stream', next_color[1]>170 and next_color[0]<100 and next_color[2]<100, True)
                auth.expect('rolling manifest bound after progress',len(next_a['segments'])<=6,True)
                first_process.wait(timeout=55)
                auth.expect('standard FFmpeg publisher succeeded',first_process.returncode,0)
                wait_until('first live room did not finish',lambda:manifest(first)['status']=='completed',12)
                auth.expect('normal RTMP completion removes active manifest',manifest(first)['segments'],[])
                def published_replay():
                    room = auth.request('GET', f'/api/lives/{first}', token=tokens['Alice'])[1]
                    return room if room.get('replay_status') in ('ready','failed') else None
                completed = wait_until('RTMP replay not finalized', published_replay, 15)
                auth.expect('RTMP replay ready',completed['replay_status'],'ready')
                video = auth.request('GET', '/api/videos/'+completed['replay_id'], token=tokens['Alice'])[1]
                auth.expect('RTMP replay source and owner channel',(video['source_live_id'],video['channel_id']),
                            (first,channel_ids['Alice']))
                auth.expect('RTMP replay retains audio',video['metadata']['has_audio'],True)
                auth.expect('RTMP replay includes complete 48-second transmission',
                            abs(video['metadata']['duration']-48)<=.5,True)
                with urllib.request.urlopen(auth.base + rooms[first]['thumbnail_url'], timeout=10) as response:
                    auth.expect('completed RTMP room retains JPEG', response.read().startswith(b'\xff\xd8'), True)
                with sqlite3.connect(auth.database) as db:
                    rows=db.execute('SELECT id,ingest_protocol,status FROM lives ORDER BY id').fetchall()
                    auth.expect('RTMP transport persisted for each accepted publisher',all(row[1]=='rtmp' for row in rows),True)
                    auth.expect('no false active state remains',all(row[2] in ('completed','failed') for row in rows),True)
                auth.expect('completed RTMP key cannot republish', auth.request('POST',f'/api/lives/{first}/ingest/start',{},a['stream_key'])[0],409)
            except Exception:
                log.flush()
                print((temp / 'server.log').read_text(errors='replace')[-6000:])
                raise
            finally:
                for process in publishers:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                service.terminate()
                service.wait(timeout=12)
    return auth.results


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--nginx',type=Path,required=True)
    parser.add_argument('--rtmp-module',type=Path,required=True)
    parser.add_argument('--rtmp-max-width',type=int,default=1280)
    parser.add_argument('--rtmp-video-kbps',type=int,default=900)
    args=parser.parse_args()
    results=run(args.source.resolve(),args.nginx.resolve(),args.rtmp_module.resolve(),args.rtmp_max_width,args.rtmp_video_kbps)
    (ROOT/'experiment/rtmp-results.json').write_text(json.dumps(results,indent=2))
    print(f'{len(results)} RTMP assertions passed')
