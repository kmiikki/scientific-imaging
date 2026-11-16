"""Compare display-source pixels and still pixels in encoded 8-bit RGB space."""
import cv2
import numpy as np

LIMITS = {'mean_y_dn':3, 'median_y_dn':3, 'p05_y_dn':4, 'p95_y_dn':4,
          'max_mean_rgb_dn':4, 'histogram_distance_dn':3,
          'low_percent_points':1, 'high_percent_points':1, 'p95_abs_y_dn':16}


def quantile(hist, fraction):
    return int(np.searchsorted(hist.cumsum(), max(1, int(np.ceil(hist.sum()*fraction)))))


def levels(image, low, high):
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    hist=cv2.calcHist([gray],[0],None,[256],[0,256]).ravel().astype(np.int64)
    mean=cv2.mean(image)
    lower=cv2.inRange(image,(low+1,)*3,(255,)*3)
    upper=cv2.inRange(image,(0,)*3,(high-1,)*3)
    return dict(mean_y_dn=float(gray.mean()), median_y_dn=float(np.searchsorted(hist.cumsum(),[(gray.size+1)//2,gray.size//2+1]).mean()),
                p05_y_dn=quantile(hist,.05),p95_y_dn=quantile(hist,.95),
                mean_rgb=list(mean[:3][::-1]), y_histogram=hist.tolist(),
                low_percent=100*(1-cv2.countNonZero(lower)/gray.size),
                high_percent=100*(1-cv2.countNonZero(upper)/gray.size)),gray


def compare(before,after,low=0,high=255):
    if before.shape!=after.shape or before.dtype!=np.uint8 or after.dtype!=np.uint8:
        raise ValueError('Comparison requires identical BGR8 geometry')
    a,ya=levels(before,low,high)
    b,yb=levels(after,low,high)
    # Row blocks bound temporary storage for full sensor frames.
    delta_hist=np.zeros(511,dtype=np.int64)
    for y in range(0,len(ya),128):
        diff=yb[y:y+128].astype(np.int16)-ya[y:y+128]
        delta_hist+=np.bincount((diff+255).ravel(),minlength=511)
    abs_hist=delta_hist[255:].copy()
    abs_hist[1:]+=delta_hist[:255][::-1]
    diff={k:abs(b[k]-a[k]) for k in ('mean_y_dn','median_y_dn','p05_y_dn','p95_y_dn')}
    diff.update(max_mean_rgb_dn=max(abs(i-j) for i,j in zip(a['mean_rgb'],b['mean_rgb'])),
                histogram_distance_dn=float(np.abs(np.cumsum(a['y_histogram'])-np.cumsum(b['y_histogram'])).sum()/ya.size),
                low_percent_points=abs(b['low_percent']-a['low_percent']),
                high_percent_points=abs(b['high_percent']-a['high_percent']),
                p95_abs_y_dn=quantile(abs_hist,.95))
    failed=[key for key,limit in LIMITS.items() if diff[key]>limit]
    return dict(result='deviation' if failed else 'within limits',failed=failed,
                reference=a,still=b,absolute_differences=diff,limits=LIMITS.copy(),
                signed_y_delta_bins_minus255_to255=delta_hist.tolist(), low=low,high=high)
