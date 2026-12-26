"""Channel and media verification using HTTP and independent FFmpeg decoding."""
import base64
import concurrent.futures
import html
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
import verify as auth

CASES = []


def check(name: str, condition: bool, purpose: str) -> None:
    """Record a case with its requirement rationale and fail on a false observation."""
    CASES.append({'name':name,'purpose':purpose,'status':'PASS' if condition else 'FAIL'})
    if not condition: raise AssertionError(name)


def wait_video(vid: str) -> dict:
    """Poll an upload until a terminal status, with a 90-second bound."""
    for _ in range(450):
        row=auth.request('GET','/api/videos/'+vid)[1]
        if row['status'] in ('ready','failed'): return row
        time.sleep(.2)
    raise AssertionError('Processing timeout')


def fixture(path: Path, color: str, sound: bool) -> None:
    """Generate an offline two-second color clip, optionally with a sine-wave audio track."""
    cmd=['ffmpeg','-v','error','-y','-f','lavfi','-i',f'color=c={color}:s=160x120:r=12:d=2']
    if sound: cmd+=['-f','lavfi','-i','sine=frequency=440:duration=2']
    subprocess.run(cmd+['-c:v','libx264','-threads','1','-pix_fmt','yuv420p','-c:a','aac',str(path)],check=True,timeout=30)


def upload(cid: int, source: bytes, title: str, token: str) -> tuple[int, dict]:
    """Upload bytes through the documented base64 JSON transport."""
    return auth.request('POST',f'/api/channels/{cid}/videos',{'title':title,'data_base64':base64.b64encode(source).decode()},token)


def download(path: str, target: Path) -> None:
    """Fetch application-controlled media into an independent decoder input file."""
    with urllib.request.urlopen(auth.base+path,timeout=10) as response:
        target.write_bytes(response.read())


def run() -> None:
    """Exercise ownership, actual media, failure cases, concurrency and persistence."""
    with tempfile.TemporaryDirectory() as temporary:
        root=Path(temporary)
        auth.app=Path(__file__).resolve().parents[1]/'solution/server.py'
        auth.database=root/'state.sqlite3'
        with auth.socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); auth.port=sock.getsockname()[1]
        auth.base=f'http://127.0.0.1:{auth.port}'
        with (root/'server.log').open('w') as auth.log:
            process=auth.start()
            try:
                for name in ('owner','other'):
                    auth.request('POST','/api/register',{'username':name,'password':'safe-password'})
                a=auth.request('POST','/api/login',{'username':'owner','password':'safe-password'})[1]['access_token']
                b=auth.request('POST','/api/login',{'username':'other','password':'safe-password'})[1]['access_token']
                c1=auth.request('POST','/api/channels',{'name':'first'},a)[1]['id']
                c2=auth.request('POST','/api/channels',{'name':'second'},b)[1]['id']
                check('C01 ownership',auth.request('PATCH',f'/api/channels/{c1}',{'name':'stolen'},b)[0]==403,'频道元数据只能由所有者修改。')
                auth.request('PATCH',f'/api/channels/{c1}',{'name':'<script>safe</script>'},a)
                with urllib.request.urlopen(auth.base+f'/channels/{c1}') as response: page=response.read().decode()
                check('C02 public page','&lt;script&gt;' in page and '<script>' not in page,'匿名频道页面可访问，且频道名称进行 HTML 转义。')
                live=auth.request('POST',f'/api/channels/{c1}/lives',{'title':'planned live'},a)[1]
                check('C03 live association',auth.request('GET',f'/api/channels/{c1}/lives')[1]['data']==[live] and auth.request('GET',f'/api/channels/{c2}/lives')[1]['data']==[],'直播资源列表按频道隔离；本测试不证明实际直播推流。')
                red=root/'red.mp4'; blue=root/'blue.mkv'
                fixture(red,'red',True); fixture(blue,'blue',False)
                check('V01 upload authorization',upload(c1,red.read_bytes(),'bad',b)[0]==403 and upload(c1,red.read_bytes(),'anonymous','')[0]==401,'匿名及非所有者不能向频道上传。')
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    jobs=[pool.submit(upload,c1,red.read_bytes(),'red',a),pool.submit(upload,c2,blue.read_bytes(),'blue',b)]
                    responses=[j.result() for j in jobs]
                check('V02 async acceptance',all(r[0]==202 and r[1]['status']=='queued' for r in responses),'上传进入后台队列，接口不把接受上传当成处理成功。')
                ids=[r[1]['id'] for r in responses]
                rows=[wait_video(v) for v in ids]
                check('V03 processing readiness',all(r['status']=='ready' for r in rows),'有效 MP4 和 MKV 输入完成真实转码。')
                check('V04 source metadata',all(r['metadata']['width']==160 and r['metadata']['height']==120 and abs(r['metadata']['duration']-2)<.3 for r in rows),'独立生成的媒体尺寸和时长与探测结果一致。')
                for index, row in enumerate(rows):
                    output=root/f'output{index}.mp4'; download(row['media_url'],output)
                    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(output),'-f','null','-'],check=True,timeout=30)
                    probe=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',str(output)]))
                    check(f'V05 decode {index}',any(s['codec_name']=='h264' and s.get('pix_fmt')=='yuv420p' for s in probe['streams']),'下载产物经 FFmpeg 完整解码，视频编码适用于浏览器。')
                    frame=subprocess.check_output(['ffmpeg','-v','error','-i',str(output),'-frames:v','1','-vf','scale=1:1','-f','rawvideo','-pix_fmt','rgb24','pipe:1'])
                    check(f'V06 content {index}',frame[0]>180 and frame[2]<60 if index==0 else frame[2]>180 and frame[0]<60,'检查实际像素颜色，防止并发上传串片或返回固定占位视频。')
                    has_audio=any(s['codec_type']=='audio' for s in probe['streams'])
                    check(f'V07 audio {index}',has_audio==(index==0) and row['metadata']['has_audio']==has_audio,'有声输入保留音轨，无声输入不会伪造音轨。')
                    if index==0:
                        pcm=subprocess.check_output(['ffmpeg','-v','error','-i',str(output),'-vn','-f','s16le','pipe:1'])
                        check('V08 audible samples',len(pcm)>10000 and any(pcm),'独立解码音频并检查存在非零采样。')
                    thumb=root/f'thumb{index}.jpg'; download(row['thumbnail_url'],thumb)
                    subprocess.run(['ffmpeg','-v','error','-i',str(thumb),'-f','null','-'],check=True,timeout=30)
                    check(f'V09 thumbnail {index}',thumb.stat().st_size>0,'缩略图是真正可解码的图片。')
                check('C04 video association',[v['id'] for v in auth.request('GET',f'/api/channels/{c1}/videos')[1]['data']]==[ids[0]],'频道视频列表不泄漏其他频道的视频。')
                path='/api/videos/'+ids[0]
                check('V10 metadata ownership',auth.request('PATCH',path,{'title':'stolen'},b)[0]==403 and auth.request('DELETE',path,token=b)[0]==403,'他人不能修改或删除视频。')
                check('V11 metadata update',auth.request('PATCH',path,{'title':'renamed'},a)[1]['title']=='renamed','所有者能更新并读取视频标题。')
                bad=upload(c1,b'not a video','corrupt',a)[1]['id']; failed=wait_video(bad)
                check('V12 invalid media',failed['status']=='failed' and failed['media_url'] is None and auth.request('GET','/api/videos/'+bad+'/media')[0]==404,'损坏或不支持的输入进入失败状态，不能成为可播放视频。')
                process.terminate(); process.wait(timeout=5)
                # Simulate the persisted job left by an interrupted worker in this disposable database.
                interrupted = 'c' * 32
                with sqlite3.connect(auth.database) as db:
                    db.execute("""INSERT INTO videos(id,channel_id,title,status,metadata,error)
                                  VALUES(?,?,?,'processing','{}','')""", (interrupted, c1, 'Interrupted upload'))
                process = auth.start()
                pending_path = '/api/videos/' + interrupted
                pending = auth.request('GET', pending_path, token=a)[1]
                check('Interrupted processing recovery',
                      pending['status'] == 'failed' and pending['media_url'] is None
                      and auth.request('GET', pending_path + '/media', token=a)[0] == 404,
                      '重启后，遗留的处理中任务应标记为失败，且无法播放。')
                check('C05 channel persistence',auth.request('GET',f'/api/channels/{c1}')[1]['name']=='<script>safe</script>','频道名称和归属跨真实服务重启保留。')
                check('V13 persistence',auth.request('GET',path)[1]['title']=='renamed' and auth.request('GET',path)[1]['status']=='ready','视频元数据与处理状态跨重启保留。')
                download(path+'/media',root/'after-restart.mp4')
                subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(root/'after-restart.mp4'),'-f','null','-'],check=True,timeout=30)
                check('V14 media persistence',(root/'after-restart.mp4').stat().st_size>0,'重启后仍能下载和独立解码持久化媒体。')
                check('V15 delete',auth.request('DELETE',path,token=a)[0]==204 and all(auth.request('GET',path+suffix)[0]==404 for suffix in ('','/media','/thumbnail')),'删除后元数据、视频和缩略图均无法通过应用接口访问。')
            finally:
                process.terminate(); process.wait(timeout=5)


if __name__=='__main__':
    out=Path(__file__).resolve().parents[1]/'experiment'
    out.mkdir(exist_ok=True)
    try: run()
    finally:
        (out/'media-results.json').write_text(json.dumps(CASES,ensure_ascii=False,indent=2))
    print(json.dumps({'passed':len(CASES),'results':CASES},ensure_ascii=False,indent=2))
