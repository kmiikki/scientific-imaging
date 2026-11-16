"""Display-only validation/status; no camera, saving or motion effects."""
import math

VIEWS = ('follow', 'fov', 'roi')

def rate(value, ceiling=30):
    if isinstance(value, bool): raise ValueError('preview fps must be numeric')
    try: value = float(value)
    except (ValueError, TypeError): raise ValueError('preview fps must be numeric') from None
    if not math.isfinite(value) or not 1 <= value <= ceiling:
        raise ValueError(f'preview fps must be 1..{ceiling:g}; startup transport ceiling cannot change at runtime')
    return value

def width(value):
    if isinstance(value, bool): raise ValueError('preview width must be an integer 64..3840')
    try: n = int(value)
    except (ValueError, TypeError, OverflowError): raise ValueError('preview width must be an integer 64..3840') from None
    if str(value) != str(n) and value != n: raise ValueError('preview width must be an integer 64..3840')
    if not 64 <= n <= 3840: raise ValueError('preview width must be an integer 64..3840')
    return n

def dimensions(w, h, display_width):
    d = width(display_width)
    if w <= 0 or h <= 0: raise ValueError('preview source geometry unavailable')
    height = max(1, round(h*d/w))
    if height > 2160: raise ValueError(f'preview height {height} exceeds 2160; select smaller width')
    return d, height

def view(value, roi_available):
    if value not in VIEWS: raise ValueError('preview view must be follow/fov/roi')
    if value == 'roi' and not roi_available: raise ValueError('ROI unavailable; preview view unchanged')
    return value

def render(blocks, *, verbose=False, provenance=None):
    lines = []
    for name, fields in blocks.items():
        lines.append(name.upper())
        lines.extend(f'  {key}: {value}' for key, value in fields.items())
    if verbose and provenance:
        lines.append('CONFIG')
        files=provenance if isinstance(provenance,list) else provenance.get('files',[])
        for item in files:
            lines.append('  '+item.get('role','file')+': '+str(item.get('path')))
        roi=None if isinstance(provenance,list) else provenance.get('roi') or provenance.get('roi_resource')
        if roi: lines.append('  ROI: '+roi_description(roi))
    return '\n'.join(lines)


def controls(settings):
    """Requested control intent; does not claim sensor integration/readback."""
    exp=settings.get('exposure',{});wb=settings.get('white_balance',{})
    return dict(exposure='auto (integration time unknown)' if exp.get('auto') else f"manual {exp.get('exposure_ms','unknown')} ms",
                gain=exp.get('gain','unknown'),white_balance='auto' if wb.get('auto') else
                f"{wb.get('ct_k')} K" if 'ct_k' in wb else f"R {wb.get('rgain','unknown')} / B {wb.get('bgain','unknown')}")

def roi_description(roi):
    source=roi.get('source')
    path=source.get('path') if isinstance(source,dict) else source
    return str(roi.get('status'))+' '+str(path or roi.get('reason') or '')
