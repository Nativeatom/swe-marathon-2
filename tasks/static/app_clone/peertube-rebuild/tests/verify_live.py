"""Validate live resource management and real-time publishing using an original video."""
import argparse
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

import verify as auth


def run(source: Path) -> list[dict]:
    """Exercise live resource, publisher authorization, media and social operations.

    Uses a disposable database and runs a finite real-time FFmpeg publisher.
    The returned records describe HTTP assertions, not browser playback.
    """
    root=Path(__file__).resolve().parents[1]
    auth.app=root/'solution/server.py'
    auth.results=[]
    assert source.is_file(),str(source)
    with tempfile.TemporaryDirectory() as temp:
        auth.database=Path(temp)/'state.sqlite3'
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));auth.port=sock.getsockname()[1]
        auth.base=f'http://127.0.0.1:{auth.port}'
        with (Path(temp)/'server.log').open('w') as auth.log:
            process=auth.start()
            publisher=None
            try:
                tokens=[]
                for name in ('Alice','bob','Josh'):
                    credentials={'username':name,'password':'test-live-password'}
                    assert auth.request('POST','/api/register',credentials)[0]==201
                    tokens.append(auth.request('POST','/api/login',credentials)[1]['access_token'])
                alice,bob,josh=tokens
                cid=auth.request('POST','/api/channels',{'name':'Alice Live'},alice)[1]['id']
                creation=f'/api/channels/{cid}/lives'
                auth.expect('anonymous live creation denied',auth.request('POST',creation,{'title':'Live'})[0],401)
                auth.expect('non-owner live creation denied',auth.request('POST',creation,{'title':'Live'},bob)[0],403)
                auth.expect('invalid audience rejected',auth.request('POST',creation,{'title':'Live','audience':'anyone'},alice)[0],400)
                status,room=auth.request('POST',creation,{'title':'Spring live'},alice)
                auth.expect('live created',status,201)
                live_id=room['id'];path=f'/api/lives/{live_id}'
                auth.expect('created offline',room['status'],'offline')
                auth.expect('public metadata no credential','ingest_key' in room or 'stream_key' in room,False)
                auth.expect('anonymous credential denied',auth.request('GET',path+'/credentials')[0],401)
                auth.expect('bob credential denied',auth.request('GET',path+'/credentials',token=bob)[0],403)
                browser=path+'/browser/start'
                auth.expect('anonymous browser publishing denied',auth.request('POST',browser,{})[0],401)
                auth.expect('viewer browser publishing denied',auth.request('POST',browser,{},bob)[0],403)
                auth.expect('denied browser start leaves room offline',auth.request('GET',path)[1]['status'],'offline')
                key=auth.request('GET',path+'/credentials',token=alice)[1]['stream_key']
                other=auth.request('POST',creation,{'title':'Second','audience':'followers'},alice)[1]
                restricted=f'/api/lives/{other["id"]}'
                auth.expect('anonymous restricted room denied',auth.request('GET',restricted)[0],403)
                auth.expect('non-follower manifest denied',auth.request('GET',restricted+'/manifest',token=josh)[0],403)
                auth.expect('non-follower listing filtered',auth.request('GET',creation,token=josh)[1]['data'],[room])
                follow=f'/api/channels/{cid}/follow'
                auth.request('PUT',follow,token=bob)
                auth.expect('follower can watch',auth.request('GET',restricted+'/manifest',token=bob)[0],200)
                auth.request('DELETE',follow,token=bob)
                auth.expect('unfollow revokes access',auth.request('GET',restricted+'/manifest',token=bob)[0],403)
                auth.expect('refollow accepted',auth.request('PUT',follow,token=bob)[0],200)
                auth.expect('refollow restores access',auth.request('GET',restricted+'/manifest',token=bob)[0],200)
                auth.request('DELETE',follow,token=bob)
                other_key=auth.request('GET',f'/api/lives/{other["id"]}/credentials',token=alice)[1]['stream_key']
                auth.expect('independent stream credentials',key!=other_key,True)
                auth.expect('wrong publisher key denied',auth.request('POST',path+'/ingest/start',{},other_key)[0],403)
                josh_channel = auth.request('POST','/api/channels',{'name':'Josh Live'},josh)[1]['id']
                josh_room = auth.request('POST',f'/api/channels/{josh_channel}/lives',{'title':'Josh room'},josh)[1]
                directory = auth.request('GET','/api/lives')[1]['data']
                auth.expect('directory includes both channels', {r['owner_username'] for r in directory}, {'Alice','Josh'})
                auth.expect('channel listing remains scoped', auth.request('GET',creation,token=alice)[1]['data'], [room,other])
                auth.expect('offline preview absent', josh_room['thumbnail_url'], None)
                auth.expect('offline thumbnail unavailable', auth.request('GET',path+'/thumbnail')[0],404)
                auth.expect('offline has no media',auth.request('GET',path+'/manifest')[1]['segments'],[])
                auth.expect('offline comments rejected',auth.request('POST',path+'/comments',{'text':'not active'},bob)[0],409)
                stalled = auth.request('POST', creation, {'title': 'Stalled publisher'}, alice)[1]
                stalled_path = f'/api/lives/{stalled["id"]}'
                stalled_key = auth.request('GET', stalled_path + '/credentials', token=alice)[1]['stream_key']
                auth.expect('stall reservation accepted', auth.request('POST', stalled_path + '/ingest/start', {}, stalled_key)[0], 201)
                started = time.monotonic()
                env=os.environ.copy();env['PEERTUBE_STREAM_KEY']=key
                publisher=subprocess.Popen([sys.executable,str(root/'solution/publish_live.py'),'--url',auth.base,'--live-id',str(live_id),'--input',str(source),'--seconds','20'],env=env,stdout=auth.log,stderr=auth.log)
                deadline=time.monotonic()+18
                while time.monotonic()<deadline:
                    manifest=auth.request('GET',path+'/manifest')[1]
                    if manifest['status']=='active': break
                    if publisher.poll() is not None: raise AssertionError('Publisher exited before active')
                    time.sleep(.3)
                auth.expect('active reports available media',manifest['status'],'active')
                auth.expect('real media fragments',len(manifest['segments'])>0,True)
                active_room=auth.request('GET',path)[1]
                auth.expect('no replay while broadcasting',active_room.get('replay_id'),None)
                session=manifest['init_url'].split('/')[-2]
                active_directory = auth.request('GET','/api/lives')[1]['data']
                auth.expect('active room first in directory', active_directory[0]['id'], live_id)
                auth.expect('room initially has no viewers', active_room['viewers'], 0)
                viewers = path + '/viewers'
                heartbeat = {'viewer_id': 'a'*32, 'watching': True}
                auth.expect('first player counted', auth.request('POST', viewers, heartbeat)[1]['viewers'], 1)
                auth.expect('duplicate heartbeat is idempotent', auth.request('POST', viewers, heartbeat)[1]['viewers'], 1)
                auth.expect('independent player counted', auth.request('POST', viewers, heartbeat | {'viewer_id':'b'*32})[1]['viewers'], 2)
                auth.expect('other room unaffected', auth.request('GET', f'/api/lives/{other["id"]}/viewers',token=alice)[1]['viewers'], 0)
                auth.expect('invalid heartbeat rejected', auth.request('POST', viewers, {'viewer_id':'invalid','watching': True})[0],400)
                auth.expect('player leaves immediately', auth.request('POST', viewers, heartbeat | {'watching': False})[1]['viewers'], 1)
                auth.expect('remaining viewer visible to other clients', auth.request('GET', viewers)[1]['viewers'], 1)
                last_heartbeat = time.monotonic()
                auth.expect('thumbnail uses public room ID', active_room['thumbnail_url'], path+'/thumbnail')
                with urllib.request.urlopen(auth.base + active_room['thumbnail_url'], timeout=10) as response:
                    preview = response.read()
                    auth.expect('live thumbnail content type',response.headers.get_content_type(),'image/jpeg')
                auth.expect('live thumbnail contains JPEG',preview.startswith(b'\xff\xd8') and preview.endswith(b'\xff\xd9'),True)
                auth.expect('active live has no known end',active_room['ended_at'],None)
                auth.expect('no total stream duration or full source URL',bool({'duration','total_duration','source_url'} & active_room.keys()),False)
                auth.expect('rolling manifest only contains published segments',0<len(manifest['segments'])<=6,True)
                latest=manifest['segments'][-1]
                prefix=latest['url'].rsplit('/',1)[0]
                auth.expect('future media unavailable',auth.request('GET',prefix+f'/seg-{latest["sequence"]+10000}.m4s')[0],404)
                auth.expect('whole media unavailable',auth.request('GET',prefix+'/video.mp4')[0],404)
                with urllib.request.urlopen(auth.base+latest['url'],timeout=10) as response:
                    fragment=response.read()
                auth.expect('finite playable fragment not entire file',b'moof' in fragment and b'mdat' in fragment and len(fragment)<16*1024*1024,True)
                auth.expect('duplicate publisher denied',auth.request('POST',path+'/ingest/start',{},key)[0],409)
                auth.expect('other stream stays offline',auth.request('GET',f'/api/lives/{other["id"]}',token=alice)[1]['status'],'offline')
                other_path=f'/api/lives/{other["id"]}'
                other_session=auth.request('POST',other_path+'/ingest/start',{},other_key)[1]['session_id']
                auth.expect('reservation alone is not active',auth.request('GET',other_path,token=alice)[1]['status'],'starting')
                auth.expect('incorrect session cannot finish',auth.request('POST',other_path+'/ingest/'+'0'*32+'/finish',{'success':True},other_key)[0],409)
                auth.expect('finish without playable media fails',auth.request('POST',other_path+'/ingest/'+other_session+'/finish',{'success':True},other_key)[1]['status'],'failed')
                failed=auth.request('GET',other_path,token=alice)[1]
                auth.expect('failed recording remains unavailable', (failed['replay_status'],failed.get('replay_id')),('failed',None))
                edge=manifest['live_edge']
                auth.expect('unauthenticated comment denied',auth.request('POST',path+'/comments',{'text':'hello'})[0],401)
                auth.expect('comment accepted',auth.request('POST',path+'/comments',{'text':'Great live!'},bob)[0],201)
                for text, expected in [('   ', 400), ('x' * 1001, 400), ('x' * 1000, 201)]:
                    auth.expect(f'live comment length {len(text)}',
                                auth.request('POST', path + '/comments', {'text': text}, bob)[0], expected)
                auth.expect('bob upvote accepted',auth.request('PUT',path+'/upvote',{},bob)[1]['upvotes'],1)
                auth.expect('duplicate vote idempotent',auth.request('PUT',path+'/upvote',{},bob)[1]['upvotes'],1)
                auth.expect('Josh separate upvote',auth.request('PUT',path+'/upvote',{},josh)[1]['upvotes'],2)
                interactions=auth.request('GET',path+'/interactions',token=josh)[1]
                auth.expect('comment attribution',interactions['comments'][0]['username'],'bob')
                auth.expect('comment text persists',interactions['comments'][0]['body'],'Great live!')
                auth.expect('bob logout',auth.request('POST','/api/logout',{},bob)[0],204)
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    later=auth.request('GET',path+'/manifest')[1]
                    if later['live_edge'] is not None and later['live_edge']>=edge+4: break
                    time.sleep(.3)
                auth.expect('live edge progresses while logged out',later['live_edge']>=edge+4,True)
                while time.monotonic() - last_heartbeat < 11:
                    time.sleep(.1)
                auth.expect('viewer still counted before 12 seconds', auth.request('GET', viewers)[1]['viewers'], 1)
                while time.monotonic() - last_heartbeat < 12.2:
                    time.sleep(.1)
                auth.expect('viewer expires after 12 seconds while live', auth.request('GET', viewers)[1]['viewers'], 0)
                auth.expect('publisher active during viewer expiry', auth.request('GET', path)[1]['status'], 'active')
                bob=auth.request('POST','/api/login',{'username':'bob','password':'test-live-password'})[1]['access_token']
                auth.expect('upvote persists across logout',auth.request('GET',path+'/interactions',token=bob)[1]['upvoted'],True)
                auth.expect('unvote',auth.request('DELETE',path+'/upvote',token=bob)[1]['upvotes'],1)
                publisher.wait(timeout=30)
                auth.expect('publisher succeeded',publisher.returncode,0)
                while time.monotonic() - started < 20.2:
                    time.sleep(.1)
                stalled_result = auth.request('GET', stalled_path, token=alice)[1]
                auth.expect('publisher stalled for 20 seconds fails', stalled_result['status'], 'failed')
                auth.expect('stalled recording unavailable', stalled_result['replay_status'], 'failed')
                auth.expect('abandoned viewer expires', auth.request('GET', viewers)[1]['viewers'], 0)
                auth.expect('live completed',auth.request('GET',path)[1]['status'],'completed')
                auth.expect('completed room ignores viewer heartbeat', auth.request('POST', viewers, heartbeat)[1]['viewers'], 0)
                auth.expect('completed stream cannot start again',auth.request('POST',path+'/ingest/start',{},key)[0],409)
                auth.expect('completed stream does not expose stale media',auth.request('GET',path+'/manifest')[1]['segments'],[])
                finish=path+'/ingest/'+session+'/finish'
                auth.expect('repeated finish accepted',auth.request('POST',finish,{'success':True},key)[0],200)
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    completed=auth.request('GET',path,token=alice)[1]
                    if completed['replay_status'] not in ('queued','processing'): break
                    time.sleep(.1)
                auth.expect('replay published',completed['replay_status'],'ready')
                replay_id=completed['replay_id']
                video_path='/api/videos/'+replay_id
                video=auth.request('GET',video_path,token=alice)[1]
                auth.expect('replay is private',video['privacy'],'private')
                auth.request('PUT',follow,token=bob)
                auth.expect('no replay link for follower',auth.request('GET',path,token=bob)[1].get('replay_id'),None)
                for suffix in ('','/media','/thumbnail','/interactions'):
                    auth.expect('follower cannot read replay '+suffix,auth.request('GET',video_path+suffix,token=bob)[0],404)
                auth.expect('follower cannot request playback',auth.request('POST',video_path+'/playback',{},bob)[0],404)
                auth.expect('replay cannot be made public',auth.request('PUT',video_path,{'title':'Replay','privacy':'public'},alice)[0],403)
                auth.expect('replay belongs to the correct channel and live',(video['channel_id'],video['source_live_id']),(cid,live_id))
                auth.expect('replay preserves both tracks', (video['metadata']['video_codec'],video['metadata']['audio_codec']),('h264','aac'))
                auth.expect('complete 20-second recording',abs(video['metadata']['duration']-20)<=.5,True)
                request=urllib.request.Request(auth.base+video['media_url'],headers={'Range':'bytes=1024-2047','Authorization':'Bearer '+alice})
                with urllib.request.urlopen(request,timeout=10) as response:
                    auth.expect('replay range seek',(response.status,len(response.read())),(206,1024))
                process.terminate();process.wait(timeout=5)
                # Simulate a crash while finalizing a second recording with a
                # missing private fragment. Recovery must not publish a partial VOD.
                with sqlite3.connect(auth.database) as db:
                    db.execute("UPDATE lives SET status='completed',session_id=? WHERE id=?",('a'*32,josh_room['id']))
                    db.execute("""INSERT INTO live_recordings(live_id,session_id,video_id,status,segment_count,duration)
                                  VALUES(?,?,?,'processing',1,2)""",(josh_room['id'],'a'*32,'b'*32))
                archive=auth.database.with_suffix('.media')/'live'/str(josh_room['id'])/('a'*32)
                archive.mkdir(parents=True)
                original=auth.database.with_suffix('.media')/'live'/str(live_id)/session/'init.mp4'
                (archive/'init.mp4').write_bytes(original.read_bytes())
                process=auth.start()
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    broken=auth.request('GET',f'/api/lives/{josh_room["id"]}',token=josh)[1]
                    if broken['replay_status']=='failed': break
                    time.sleep(.1)
                auth.expect('missing archived segment fails on recovery',broken['replay_status'],'failed')
                auth.expect('incomplete replay stays private',auth.request('GET','/api/videos/'+'b'*32)[0],404)
                with urllib.request.urlopen(auth.base + path + '/thumbnail', timeout=10) as response:
                    auth.expect('completed thumbnail persists after restart', response.read().startswith(b'\xff\xd8'),True)
                auth.expect('completed metadata persists',auth.request('GET',path)[1]['status'],'completed')
                auth.expect('replay link persists',auth.request('GET',path,token=alice)[1]['replay_id'],replay_id)
                auth.expect('repeat finish after restart',auth.request('POST',finish,{'success':True},key)[0],200)
                videos=auth.request('GET',f'/api/channels/{cid}/videos',token=alice)[1]['data']
                auth.expect('only one replay created',[v['id'] for v in videos],[replay_id])
                auth.expect('comments and vote count persist',auth.request('GET',path+'/interactions',token=josh)[1]['upvotes'],1)
                auth.expect('invalid permanent flag rejected',auth.request('POST',creation,{'title':'Room','permanent':'yes'},alice)[0],400)
                config={'title':'Reusable','permanent':True,'audience':'followers'}
                reusable=auth.request('POST',creation,config,alice)[1]
                reusable_path=f'/api/lives/{reusable["id"]}'
                reusable_key=auth.request('GET',reusable_path+'/credentials',token=alice)[1]['stream_key']
                start_path=reusable_path+'/ingest/start'
                first=auth.request('POST',start_path,{},reusable_key)[1]['session_id']
                auth.expect('simultaneous reservation denied',auth.request('POST',start_path,{},reusable_key)[0],409)
                first_finish=reusable_path+'/ingest/'+first+'/finish'
                auth.expect('empty session fails',auth.request('POST',first_finish,{'success':True},reusable_key)[1]['status'],'failed')
                auth.expect('permanent room returns offline',auth.request('GET',reusable_path,token=bob)[1]['status'],'offline')
                second=auth.request('POST',start_path,{},reusable_key)[1]['session_id']
                auth.expect('new reservation uses a fresh session',first!=second,True)
                auth.expect('stale finish denied',auth.request('POST',first_finish,{'success':True},reusable_key)[0],409)
                auth.expect('new session survives stale finish',auth.request('GET',reusable_path,token=alice)[1]['status'],'starting')
                process.terminate();process.wait(timeout=5);process=auth.start()
                restored=auth.request('GET',reusable_path,token=bob)[1]
                auth.expect('room survives interrupted broadcast',(restored['status'],restored['audience'],restored['permanent'],restored['watch_url']),
                            ('offline','followers',True,reusable['watch_url']))
                history=auth.request('GET',reusable_path+'/sessions',token=alice)[1]['data']
                auth.expect('independent failed sessions in history',[(s['session_id'],s['status']) for s in history],[(first,'failed'),(second,'failed')])
                auth.expect('unrelated viewer cannot read history',auth.request('GET',reusable_path+'/sessions',token=josh)[0],403)
                auth.expect('offline room has no current media',auth.request('GET',reusable_path+'/manifest',token=bob)[1]['segments'],[])
                auth.expect('publisher key survives restart',auth.request('GET',reusable_path+'/credentials',token=alice)[1]['stream_key'],reusable_key)
            except Exception:
                auth.log.flush();print((Path(temp)/'server.log').read_text()[-5000:])
                raise
            finally:
                if publisher and publisher.poll() is None: publisher.terminate();publisher.wait(timeout=10)
                process.terminate();process.wait(timeout=5)
    return auth.results


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=Path.home()/'test-videos/spring.webm')
    arguments=parser.parse_args()
    result=run(arguments.source.resolve())
    path=Path(__file__).resolve().parents[1]/'experiment/live-results.json'
    path.write_text(json.dumps(result,indent=2))
    print(f'{len(result)} live assertions passed')
