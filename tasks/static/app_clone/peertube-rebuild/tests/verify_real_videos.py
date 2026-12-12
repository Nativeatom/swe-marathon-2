"""Exercise real WebM inputs without altering the source movie collection."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import verify as auth
from verify_media import upload, wait_video, download


def probe(path: Path) -> dict:
    """Read actual container and stream metadata with an independent ffprobe."""
    return json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-show_format','-of','json',str(path)]))


def run(source_dir: Path, output: Path) -> None:
    """Extract codec-preserving short samples, upload them, and verify conversion."""
    files=sorted(source_dir.glob('*.webm'))
    if not files: raise RuntimeError('No WebM source videos found')
    results=[]
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)
        auth.app=Path(__file__).resolve().parents[1]/'solution/server.py'
        auth.database=root/'state.sqlite3'
        with auth.socket.socket() as sock:
            sock.bind(('127.0.0.1',0)); auth.port=sock.getsockname()[1]
        auth.base=f'http://127.0.0.1:{auth.port}'
        with (root/'server.log').open('w') as auth.log:
            process=auth.start()
            try:
                account={'username':'realvideo','password':'real-video-password'}
                assert auth.request('POST','/api/register',account)[0]==201
                token=auth.request('POST','/api/login',account)[1]['access_token']
                cid=auth.request('POST','/api/channels',{'name':'Real movie samples'},token)[1]['id']
                for source in files:
                    clip=root/'input.webm'
                    subprocess.run(['ffmpeg','-v','error','-y','-ss','30','-i',str(source),'-t','2','-map','0:v:0','-map','0:a:0?','-c','copy',str(clip)],check=True,timeout=60)
                    assert clip.stat().st_size<23*1024*1024, 'Sample exceeds JSON upload limit'
                    input_info=probe(clip)
                    status,accepted=upload(cid,clip.read_bytes(),source.stem,token)
                    assert status==202
                    row=wait_video(accepted['id'])
                    assert row['status']=='ready',row
                    target=root/'output.mp4'; download(row['media_url'],target)
                    info=probe(target)
                    subprocess.run(['ffmpeg','-v','error','-xerror','-i',str(target),'-f','null','-'],check=True,timeout=60)
                    iv=next(s for s in input_info['streams'] if s['codec_type']=='video')
                    ov=next(s for s in info['streams'] if s['codec_type']=='video')
                    oa=next(s for s in info['streams'] if s['codec_type']=='audio')
                    assert ov['codec_name']=='h264' and ov['pix_fmt']=='yuv420p' and oa['codec_name']=='aac'
                    assert (iv['width'],iv['height'])==(ov['width'],ov['height'])
                    assert abs(float(info['format']['duration'])-float(input_info['format']['duration']))<1
                    assert row['metadata']['video_codec']==iv['codec_name']
                    thumb=root/'thumb.jpg'; download(row['thumbnail_url'],thumb)
                    subprocess.run(['ffmpeg','-v','error','-i',str(thumb),'-f','null','-'],check=True,timeout=20)
                    results.append({'source':str(source),'source_bytes':source.stat().st_size,'sample_bytes':clip.stat().st_size,'input_video_codec':iv['codec_name'],'input_audio_codec':next(s['codec_name'] for s in input_info['streams'] if s['codec_type']=='audio'),'width':iv['width'],'height':iv['height'],'sample_duration':input_info['format']['duration'],'output_video_codec':ov['codec_name'],'output_audio_codec':oa['codec_name'],'status':'PASS'})
                    output.write_text(json.dumps(results,indent=2))
                    print(source.name,'PASS',flush=True)
            finally:
                process.terminate(); process.wait(timeout=5)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--source-dir',type=Path,default=Path('/home/ubuntu/test-videos'))
    parser.add_argument('--output',type=Path,default=Path('experiment/real-video-results.json'))
    args=parser.parse_args()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    run(args.source_dir,args.output)
