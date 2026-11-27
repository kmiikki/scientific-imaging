"""Headless numeric and filesystem checks for the restored image commands."""
import csv
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / 'apps/analysis/image'
ROI = ROOT / 'apps/roi/extraction'
PERSPECTIVE = ROOT / 'apps/geometry/perspective'


class HistoricalGeometry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        yy, xx = np.indices((48, 60))
        self.image = np.stack([xx * 3, yy * 4, 200 - xx], axis=-1).astype('uint8')
        cv2.imwrite(str(self.folder/'sample.png'), self.image)

    def invoke(self, tool, *args, responses='', path=IMAGE):
        env = {**os.environ, 'MPLBACKEND': 'Agg', 'OPENBLAS_NUM_THREADS': '1'}
        result = subprocess.run([sys.executable, '-B', str(path / (tool+'.py')), *args],
                                cwd=self.folder, input=responses, capture_output=True,
                                text=True, env=env, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout[-1200:] + result.stderr)
        return result.stdout

    def image_output(self, path):
        image = cv2.imread(str(self.folder/path), cv2.IMREAD_UNCHANGED)
        self.assertIsNotNone(image, path)
        return image

    def test_levels_resize_png_and_frame(self):
        self.invoke('levels-batch','-bp','10','-wp','180','-gamma','2','-obp','7','-owp','211','-png')
        levels = np.clip((self.image.astype(np.float32)-10)/170,0,255)**np.float32(0.5)
        np.testing.assert_array_equal(self.image_output('levels/sample.png'),
                                      np.clip(levels*204+7,0,255).astype('uint8'))
        self.invoke('resize-batch', responses='\n\n30\n')
        np.testing.assert_array_equal(self.image_output('resize_x/sample.png'),
                                      cv2.resize(self.image,(30,24),interpolation=cv2.INTER_CUBIC))
        self.invoke('pics2png')
        np.testing.assert_array_equal(self.image_output('png/sample.png'),self.image)
        self.invoke('frame2images','-a','65','-b','48','-c','e00040','-x','10','-y','-1','-o','0.5')
        canvas = np.empty((48,65,3), dtype='uint8')
        canvas[:] = (64,0,224)
        base = canvas.copy()
        canvas[:47,10:65] = self.image[1:48,:55]
        np.testing.assert_array_equal(self.image_output('img/sample.png'),
                                      cv2.addWeighted(canvas,.5,base,.5,0))

    def test_historical_matrix_conversion_and_single_pixel(self):
        legacy=self.folder/'roixy.ini'
        legacy.write_text('width,7\nheight,5\nroi_x0,6\nroi_y0,4\nroi_w,1\nroi_h,1\n')
        before=legacy.read_bytes()
        self.invoke('roi-ini2json','roixy.ini',path=ROI)
        converted=json.loads((self.folder/'roi.json').read_text())
        self.assertEqual(converted['roi']['absolute'],
                         dict(x0=6, y0=4, x1=6, y1=4, width=1, height=1))
        self.assertEqual(converted['image']['width'], 7)
        self.assertEqual(legacy.read_bytes(),before)

    def test_relative_legacy_roi_conversion(self):
        original = self.folder/'roi.ini'
        original.write_text('scale;coordinate name;value\n'+
                            ''.join('original;'+key+';'+str(value)+'\n' for key,value in
                                    [('img_x0',0),('img_x1',60),('img_y0',0),('img_y1',48),
                                     ('crop_x0',9),('crop_x1',28),('crop_y0',11),('crop_y1',16)]))
        before=original.read_bytes()
        self.invoke('roi-ini2json','roi.ini',path=ROI)
        converted=json.loads((self.folder/'roi.json').read_text())
        self.assertEqual(converted['roi']['absolute'],
                         dict(x0=9, y0=11, x1=27, y1=15, width=19, height=5))
        self.assertEqual(converted['roi']['relative'],
                         dict(x0=9/60, y0=11/48, width=19/60, height=5/48))
        self.assertEqual(original.read_bytes(),before)

    def test_autocrop_modes(self):
        # A chromatic border has the same arithmetic channel mean as the background.
        img=np.full((20,20,3),40,dtype='uint8')
        img[2:18,2:18]=(0,40,80)
        img[5:15,6:14]=(70,70,70)
        cv2.imwrite(str(self.folder/'chromatic.png'),img)
        for options,expected,output in [((),[2,2,16,16],'modern'),(('--legacy-channel-mean',),[6,5,8,10],'legacy')]:
            self.invoke('roi-autocrop','chromatic.png','-a','-o',output+'.json',*options,path=ROI)
            data=json.loads((self.folder/(output+'.json')).read_text())
            self.assertEqual([data['roi']['absolute'][k] for k in ('x0','y0','width','height')],expected)

    def test_calibration_and_pitch(self):
        image = np.full((128,192,3),17,dtype='uint8')
        image[26:101,39:149] = (80,143,209)
        cv2.imwrite(str(self.folder/'rect.png'),image)
        self.invoke('calen','rect.png','-a','-n','-s','-d','1',responses='\n\n\n10\n')
        for tag,axis in [('x',0),('y',1)]:
            data = np.loadtxt(self.folder/(tag+'data-rect.csv'),delimiter=',')
            np.testing.assert_allclose(data[:,1],image.mean(axis=axis).mean(axis=1),atol=5.1e-7,rtol=0)
        log=(self.folder/'rect.log').read_text()
        self.assertIn('Width : 11.0 mm',log)
        self.assertIn('Height: 7.5 mm',log)
        ylog=log.split('Peak Y directional analysis')[1]
        self.assertIn('start value    : 17.0',ylog)
        self.invoke('calen','rect.png','-a','-n','-s','-d','2',responses='\n\n\n10\n')
        self.assertEqual((self.folder/'ydata-rect.csv').read_text().splitlines()[0],
                         '# Y coordinate, Grayscale value, 2nd derivative')
        rows=np.indices((128,192))[0]
        gray=np.where(rows % 20 < 5,210,20).astype('uint8')
        cv2.imwrite(str(self.folder/'grid.png'),gray)
        out=self.invoke('calscale','grid.png','-d',responses='mm\nn\nn\n10\n20\n\n')
        self.assertIn('Calibration value: 20.0 pixels/mm',out)
        out=self.invoke('calscale','grid.png','-d',responses='bad mm\n1/4 mm\nn\nn\n10\n20\n\n')
        self.assertIn('Calibration value: 80.0 pixels/mm',out)
        self.invoke('pitch','grid.png','-d',responses='mm\n10\nn\nn\n10\n20\n\n')
        with (self.folder/'capdata-grid.csv').open() as f:
            records=list(csv.reader(f))
        peaks=np.array([int(row[0]) for row in records[1:]])
        np.testing.assert_array_equal(np.diff(peaks),20)
        for name in ('sample.png','rect.png'):
            (self.folder/name).unlink()
        cv2.imwrite(str(self.folder/'grid2.png'),gray)
        self.invoke('pitch','-d','-i',responses='mm\n10\nn\nn\n10\n20\n\n')
        with (self.folder/(self.folder.name+'.csv')).open() as f:
            summary=list(csv.DictReader(f))
        self.assertEqual([row['Name'] for row in summary],['grid','grid2'])
        self.assertEqual([float(row['Pitch mean(mm)']) for row in summary],[2.,2.])
        self.assertTrue((self.folder/('capi-'+self.folder.name+'.png')).is_file())

    def test_legacy_perspective(self):
        H=np.array([[1.,.04,-3.5],[-.08,1.1,4],[.0002,.0001,1.]],dtype='float32')
        with (self.folder/'ptmdata.csv').open('w',newline='') as f:
            w=csv.writer(f)
            for prefix, matrix, point_name, size in [('',np.eye(3),'PTS2',(60,48)),('Extended ',H,'EPTS2',(42,37))]:
                w.writerow(['# '+prefix+('perspective' if prefix else 'Perspective')+' transformation matrix'])
                w.writerows(matrix)
                w.writerow(['# '+point_name])
                w.writerows([[0,0],[size[0],0],[0,size[1]],list(size)])
        self.invoke('ptbatch','ptmdata.csv',path=PERSPECTIVE)
        np.testing.assert_array_equal(self.image_output('pt/pt-sample.png'),cv2.warpPerspective(self.image,H,(42,37)))


if __name__ == '__main__':
    unittest.main()
