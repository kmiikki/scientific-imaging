"""Regression coverage for full-resolution source selection overlays."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np
import ptransform_extended as app


class SelectionOverlayTests(unittest.TestCase):
    def test_drawing_keeps_source_and_fractional_corners_unchanged(self):
        source=np.full((160,240,3),70,np.uint8)
        points=np.array([[30.25,25.5],[205.5,25.5],[205.5,130.25],[30.25,130.25]])
        before=source.copy(); original_points=points.copy()
        overlay=app.draw_selection_overlay(source,points)
        np.testing.assert_array_equal(source,before)
        np.testing.assert_array_equal(points,original_points)
        self.assertEqual(overlay.shape,source.shape)
        # Four markers and all four edges, including the closing left edge.
        for x,y in ((30,25),(205,25),(205,130),(30,130)):
            self.assertTrue(np.any(np.all(overlay[y-9:y+10,x-9:x+10]==(0,0,255),axis=2)))
        for x,y in ((110,25),(205,75),(110,130),(30,75)):
            np.testing.assert_array_equal(overlay[y,x],(255,0,0))
        np.testing.assert_array_equal(overlay[75,110],source[75,110])

    def test_cli_and_gui_selection_preserve_previous_outputs(self):
        # The v4 calibration and matrices were frozen from the original CLI output.
        fixture = Path(__file__).parent / "tests/fixtures/perspective_v4_outputs.json"
        reference = json.loads(fixture.read_text())
        expected = reference["calibration"]
        geometry = expected["transformation"]
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            image=np.random.default_rng(10).integers(0,256,(160,240,3),dtype=np.uint8)
            source=root/'grid.png';cv2.imwrite(str(source),image)
            original_bytes=source.read_bytes()
            points=np.array([[30.25,25.5],[205.5,25.5],[205.5,130.25],[30.25,130.25]])
            options=['--no-detection','--non-interactive','--grid-cells-x','8',
                     '--grid-cells-y','5','--output-width-px','320']
            corners=['--corners',*(str(v) for v in points.ravel())]
            def run(folder,gui=False):
                output=root/folder/'rectified-grid.png'
                argv=['ptransform_extended.py',str(source),*options,'--output',str(output)]
                if not gui:argv+=corners
                with patch.object(sys,'argv',argv),patch.object(app,'select_points',return_value=points),contextlib.redirect_stdout(io.StringIO()):
                    app.main()
                return output
            # Use the frozen mappings as independent oracles for all transformed
            # pixels. The platform's OpenCV handles interpolation and PNG encoding.
            def expected_png(matrix, size):
                pixels = cv2.warpPerspective(image, np.asarray(matrix), tuple(size),
                                             flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
                success, encoded = cv2.imencode(".png", pixels)
                self.assertTrue(success)
                return encoded.tobytes()

            rectified = expected_png(geometry["output_homography"], geometry["output_size_px"])
            cropped = expected_png(reference["reference_homography"], reference["reference_size_px"])
            for gui in (False,True):
                with self.subTest(gui=gui):
                    output=run('gui' if gui else 'cli',gui)
                    overlay_path=output.with_name('m-grid.png')
                    overlay=cv2.imread(str(overlay_path))
                    self.assertIsNotNone(overlay)
                    self.assertEqual(overlay.shape,image.shape)
                    np.testing.assert_array_equal(overlay,app.draw_selection_overlay(image,points))
                    self.assertEqual(source.read_bytes(),original_bytes)
                    self.assertEqual(output.read_bytes(),rectified)
                    self.assertEqual(output.with_name('rectified-grid-reference.png').read_bytes(),cropped)
                    metadata=json.loads(output.with_name('rectified-grid-calibration.json').read_text())
                    self.assertEqual(metadata.pop('overlay_image'),'m-grid.png')
                    self.assertEqual(metadata,expected)

    def test_gui_preview_uses_shared_renderer(self):
        source=np.zeros((160,240,3),np.uint8)
        callback={}
        def install(window,mouse):callback['mouse']=mouse
        def key(delay):
            for x,y in ((30,25),(205,25),(205,130),(30,130)):
                callback['mouse'](cv2.EVENT_LBUTTONDOWN,x,y,0,None)
            return 13
        with patch.object(cv2,'namedWindow'),patch.object(cv2,'setMouseCallback',side_effect=install),patch.object(cv2,'imshow') as show,patch.object(cv2,'waitKey',side_effect=key),patch.object(cv2,'destroyWindow'),patch.object(app,'draw_selection_overlay',wraps=app.draw_selection_overlay) as draw,contextlib.redirect_stdout(io.StringIO()):
            points=app.select_points(source)
        self.assertEqual(draw.call_count,5)
        np.testing.assert_array_equal(show.call_args.args[1],app.draw_selection_overlay(source,points))
        self.assertFalse(np.any(source))


if __name__=='__main__':unittest.main()
