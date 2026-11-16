"""Resolve camera numeric prompt labels/defaults without a UI dependency."""
def numeric_spec(label, control, *, unit='', fallback=1, minimum=0, scale=1):
    lo=control.get('min',minimum)*scale
    hi=control.get('max')
    hi=None if hi is None else hi*scale
    default=next((control[k]*scale for k in ('default','default_value','value') if control.get(k) is not None),fallback)
    default=max(lo,min(default,hi)) if hi is not None else max(lo,default)
    step=control.get('step')
    step=None if step is None else step*scale
    limits=f'{lo:g}..{hi:g}' if hi is not None else f'>= {lo:g}'
    return dict(label=f'{label} ({limits}'+(' '+unit if unit else '')+')',
                default=default,minimum=lo,maximum=hi,step=step)
