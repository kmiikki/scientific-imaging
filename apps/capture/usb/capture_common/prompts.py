"""Generic default-aware terminal prompts; no camera/application policy."""
import math
from .values import number, compact_number

class Prompts:
    def __init__(self,settings,locked=None,read=input,write=print):
        self.settings=settings; self.locked=locked or {}; self.read=read; self.write=write
    def explicit(self,path):
        node=self.locked
        for k in path.split('.'):
            if not isinstance(node,dict) or k not in node:return False
            node=node[k]
        return True
    def get(self,path,default=None):
        node=self.settings
        for k in path.split('.'):
            if not isinstance(node,dict) or k not in node:return default
            node=node[k]
        return node
    def set(self,path,value):
        keys=path.split('.'); node=self.settings
        for k in keys[:-1]:node=node.setdefault(k,{})
        node[keys[-1]]=value
        return value
    def ask(self,path,label,default=None,parse=str):
        default=self.get(path,default)
        if self.explicit(path):
            self.write(f'{label}: {compact_number(default)} (command line)')
            return default
        shown='none' if default is None else ('yes' if default is True else 'no' if default is False else compact_number(default))
        while True:
            raw=self.read(f'{label} [{shown}]: ').strip()
            try:
                value=default if raw=='' else parse(raw)
                # Validate defaults too; a stale camera setting must not bypass validation.
                if raw=='' and default is not None:
                    value=parse(str(default))
                return self.set(path,value)
            except (ValueError,TypeError) as exc:self.write(f'Invalid value: {exc}')
    def yes(self,path,label,default=False):
        def parse(s):
            if s.lower() in ('y','yes','true'):return True
            if s.lower() in ('n','no','false'):return False
            raise ValueError('enter y or n')
        return self.ask(path,label,default,parse)
    def numeric(self,path,label,default,*,minimum=0,maximum=None,integer=False,optional=False,step=None):
        def parse(s):
            if optional and s.lower() in ('none','unlimited'):return None
            v=int(s) if integer else float(s)
            v=number(v,label,minimum=minimum,maximum=maximum,integer=integer)
            if step is not None and step>0 and not math.isclose((v-minimum)/step,round((v-minimum)/step),abs_tol=1e-7):
                raise ValueError(f'value must follow step {step:g} from {minimum:g}')
            return v
        return self.ask(path,label,default,parse)
    def choice(self,path,label,choices,default):
        def parse(s):
            if s not in choices:raise ValueError('choose '+', '.join(map(str,choices)))
            return s
        return self.ask(path,label+' ('+'/'.join(map(str,choices))+')',default,parse)


def choose_index(ui,label,items,default=0,*,show_recommended=False):
    for i,text in enumerate(items,1):ui.write(f'  {i}: {text}')
    if show_recommended:ui.write(f'Recommended: {items[default]} [{default+1}]')
    while True:
        raw=ui.read(f'{label} [1..{len(items)}, default {default+1}]: ').strip()
        try:
            n=default if not raw else int(raw)-1
            if not 0<=n<len(items):raise ValueError()
            return n
        except ValueError:ui.write('Select one of the listed numbers.')

