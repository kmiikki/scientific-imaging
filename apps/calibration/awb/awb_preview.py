"""Display-only ROI / neutral reference; measurements always use source pixels."""
import numpy as np


def neutral_reference_view(bgr, roi, max_width, max_height, cv):
    """Equal panes touch at the seam. Markers and text stay in outer margins."""
    h, w = bgr.shape[:2]
    x0, y0, x1, y1 = roi.rect(w, h)
    patch = bgr[y0:y1, x0:x1]
    top, bottom = 42, 22
    if max_width < 4 or max_height <= top + bottom:
        raise ValueError('Preview area too small')
    factor = min(max_width / (2*patch.shape[1]), (max_height-top-bottom)/patch.shape[0])
    pw, ph = max(1, int(patch.shape[1]*factor)), max(1, int(patch.shape[0]*factor))
    left = cv.resize(patch, (pw, ph), interpolation=cv.INTER_NEAREST)
    # Mean of channel means of ORIGINAL pixels, not of the resized display.
    gray_mean = float(patch.mean(axis=(0, 1)).mean())
    gray_display = int(np.clip(np.rint(gray_mean), 0, 255))
    canvas = np.full((top+ph+bottom, 2*pw, 3), 32, np.uint8)
    canvas[top:top+ph, :pw] = left
    canvas[top:top+ph, pw:] = gray_display
    seam = pw
    # Triangle tips terminate immediately outside the image area.
    for points in ([(seam-5,top-10),(seam+5,top-10),(seam,top-1)],
                   [(seam-5,top+ph+10),(seam+5,top+ph+10),(seam,top+ph)]):
        cv.fillConvexPoly(canvas, np.asarray(points, np.int32), (255,255,255))
    for text, x in (('ROI', 5), ('Neutral reference', pw+5)):
        text_width = cv.getTextSize(text, cv.FONT_HERSHEY_SIMPLEX, 1., 1)[0][0]
        scale = min(.5, (pw-10)/max(text_width,1))
        if scale >= .15:  # very small native-size ROIs retain markers and metadata
            cv.putText(canvas, text, (x, 22), cv.FONT_HERSHEY_SIMPLEX, scale,
                       (230,230,230), 1, cv.LINE_AA)
    return canvas, dict(seam_x=seam, image_y=top, pane_width=pw, pane_height=ph,
                        gray_mean=gray_mean, gray_display=gray_display)
