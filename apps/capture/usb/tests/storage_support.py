"""Small real-codec fixture/oracles; no camera and no runtime report dependency."""
from dataclasses import replace
from pathlib import Path
import json,subprocess,hashlib
from vrecorder.storage_protocol import StreamContract,EncodedPacket


def command(argv):
    p=subprocess.run(list(map(str,argv)),capture_output=True,timeout=30)
    if p.returncode:raise AssertionError((argv,p.returncode,p.stderr.decode(errors='replace')))
    return p.stdout


def unhex(data):
    return bytes.fromhex(''.join(line.split(':',1)[1].split('  ',1)[0].replace(' ','') for line in data.splitlines() if ':' in line))


def make_fixture(directory,codec='ffv1',pixel='yuv420p',n=12,size='64x48',known=True):
    path=directory/(codec+'-'+pixel+'.mkv')
    argv=['ffmpeg','-hide_banner','-v','error','-n','-f','lavfi','-i',f'testsrc2=size={size}:rate=200','-frames:v',str(n),'-an']
    if known:argv+=['-vf','setsar=4/3,setparams=range='+('limited' if codec=='ffv1' else 'full')+':color_primaries=bt709:color_trc=bt709:colorspace=bt709']
    argv+=['-c:v',codec,'-threads','1','-pix_fmt',pixel]
    argv+=['-level','3','-g','12'] if codec=='ffv1' else ['-q:v','3']
    if known:argv+=['-color_range','tv' if codec=='ffv1' else 'pc','-colorspace','bt709','-color_primaries','bt709','-color_trc','bt709']
    argv+=[str(path)];command(argv)
    (directory/(path.stem+'.command.json')).write_text(json.dumps(argv))
    doc=json.loads(command(['ffprobe','-v','error','-show_streams','-show_packets','-show_data','-of','json',path]));s=doc['streams'][0]
    contract=StreamContract(s['width'],s['height'],unhex(s.get('extradata','')),codec=33 if codec=='ffv1' else 7,
        pixel_format={'yuv420p':0,'yuv422p':4,'yuv444p':5,'yuvj420p':12,'yuvj422p':13,'yuvj444p':14}[s['pix_fmt']],
        color_range={None:0,'tv':1,'pc':2}[s.get('color_range')],primaries={None:2,'bt709':1,'bt470bg':5}[s.get('color_primaries')],
        transfer={None:2,'bt709':1}[s.get('color_transfer')],color_space={None:2,'bt709':1,'bt470bg':5}[s.get('color_space')],
        chroma={None:0,'left':1,'center':2,'topleft':3}[s.get('chroma_location')],
        sar_num=int(s.get('sample_aspect_ratio','0:1').split(':')[0]),sar_den=int(s.get('sample_aspect_ratio','0:1').split(':')[1]))
    packets=[(unhex(p['data']),1 if 'K' in p.get('flags','') else 0) for p in doc['packets']]
    return dict(path=path,contract=contract,packets=packets,n=n,pixel=s['pix_fmt'])


def packets_for(fixture,pts=None,durations=None):
    n=fixture['n'];pts=pts or [j*5000 for j in range(n)];durations=durations or [5000]*n
    for j,((payload,flags),time,duration) in enumerate(zip(fixture['packets'],pts,durations)):
        yield EncodedPacket(j,time,time,duration,payload,flags,2 if duration else 0)


def pixels(path,pixel,filters=None):
    args=['ffmpeg','-v','error','-threads','1','-i',path,'-map','0:v:0']
    if filters:args+=['-vf',filters]
    return command(args+['-fps_mode','passthrough','-pix_fmt',pixel,'-f','rawvideo','pipe:1'])
