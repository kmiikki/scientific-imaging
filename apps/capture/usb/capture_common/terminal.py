"""Reusable nonblocking terminal UI. Only this thread renders the live terminal.

Linux: termios + select; Windows: msvcrt. No camera/scheduler calls from input.
Normal output is bounded; hidden message counts replace unbounded scroll buffers.
"""
import os
import queue
import shutil
import sys
import threading
import time

class Terminal:
    def __init__(self,enabled,*,parse_command,quit_event,help_text,stream=None,reader=None):
        self.parse_command=parse_command
        self.quit_event=quit_event
        self.help_text=help_text
        self.stream=stream or sys.stdout
        self.enabled=bool(enabled and (reader is not None or self.stream.isatty()))
        self.reader=reader;self.commands=queue.Queue(maxsize=256);self.output=queue.Queue(maxsize=256)
        self.stop_event=threading.Event();self.thread=None;self.original=None
        self.command_line=False;self.echo=True;self.overlay=None;self.confirm=False;self.text=''
        self.hidden=0;self.snapshot={};self.lock=threading.Lock();self._escape=False
        self._prompt_visible=False
    def start(self):
        if self.enabled:
            self._prepare()
            self.thread=threading.Thread(target=self._run,name='capture-terminal',daemon=True)
            self.thread.start()
        return self
    def _prepare(self):
        if self.reader is not None:return
        if os.name=='nt':
            import ctypes
            kernel=ctypes.windll.kernel32
            handle=kernel.GetStdHandle(-11);mode=ctypes.c_ulong()
            if kernel.GetConsoleMode(handle,ctypes.byref(mode)):
                self.original=(handle,mode.value)
                if not kernel.SetConsoleMode(handle,mode.value|4):raise RuntimeError('Terminal does not support ANSI output')
        else:
            import termios
            fd=sys.stdin.fileno();self.original=termios.tcgetattr(fd)
            mode=termios.tcgetattr(fd);mode[3]&=~(termios.ICANON|termios.ECHO)
            mode[6][termios.VMIN]=0;mode[6][termios.VTIME]=0
            termios.tcsetattr(fd,termios.TCSANOW,mode)
    def _read_key(self):
        if self.reader is not None:return self.reader()
        if os.name=='nt':
            import msvcrt
            if msvcrt.kbhit():
                key=msvcrt.getwch()
                if key in ('\x00','\xe0'):
                    msvcrt.getwch();return ''
                return key
            self.stop_event.wait(.02);return ''
        import select
        if select.select([sys.stdin],[],[],.02)[0]:
            b=os.read(sys.stdin.fileno(),1)
            if not b:self.stop_event.set();return ''
            return b.decode('utf-8',errors='ignore')
        return ''
    def emit(self,text,*,essential=False):
        if not self.enabled:
            if self.echo or essential:print(text,file=self.stream,flush=True)
            return
        try:self.output.put_nowait(('message',str(text),essential))
        except queue.Full:
            if essential:
                # Give command results priority over queued ordinary echo.
                try:self.output.get_nowait()
                except queue.Empty:pass
                self.output.put_nowait(('message',str(text),True))
            with self.lock:self.hidden+=1
    def page(self,kind):
        if not self.enabled:
            with self.lock:state=dict(self.snapshot)
            self.emit(self.help_text if kind=='help' else '\n'.join(f'{k}: {v}' for k,v in state.items()),essential=True)
            return
        try:self.output.put_nowait(('page',kind,True))
        except queue.Full:self.emit('Display queue busy; retry '+kind+'.',essential=True)
    def set_echo(self,on):
        self.echo=on
    def update(self,snapshot):
        with self.lock:self.snapshot=dict(snapshot)
    def drain(self):
        while True:
            try:yield self.commands.get_nowait()
            except queue.Empty:return
    def _queue(self,event):
        try:self.commands.put_nowait(event)
        except queue.Full:self.emit('Command queue is full; command rejected. Retry after pending commands finish.',essential=True)
    def feed_key(self,key):
        """Pure input state transitions; directly testable without terminal I/O."""
        if not key:return
        if self.overlay:
            self.overlay=None;self._overlay_closed=True
            return
        if self.confirm:
            if key=='\x1b':self.text='';self.confirm=False;self.emit('Session continues.',essential=True)
            elif key in ('\r','\n'):
                if self.text.lower() in ('y','yes'):self._queue(self.quit_event())
                else:self.emit('Session continues.',essential=True)
                self.confirm=False;self.text=''
            elif key in ('\x7f','\b'):self.text=self.text[:-1]
            elif key.isprintable() and len(self.text)<8:self.text+=key
            return
        if key=='\t':
            if not self.text:self.command_line=not self.command_line
            return
        if not self.command_line:return
        if key=='\x1b':self.text='';return
        if key in ('\x7f','\b'):self.text=self.text[:-1];return
        if key in ('\r','\n'):
            line=self.text;self.text=''
            try:event=self.parse_command(line)
            except ValueError as exc:self.emit(f'Command error: {exc}',essential=True);return
            if event is None:return
            if event.action=='quit':self.confirm=True;return
            self._queue(event)
            return
        if key.isprintable() and len(self.text)<512:self.text+=key
    def _write(self,text):
        self.stream.write(text);self.stream.flush()
    def _prompt(self):
        with self.lock:cycle=self.snapshot.get('Cycle',0)
        return 'End capture session? [y/N]: '+self.text if self.confirm else f'C{cycle:04d} E{"+" if self.echo else "-"}> '+self.text
    def _draw(self):
        columns,rows=shutil.get_terminal_size((80,24))
        columns=max(columns,20);rows=max(rows,4)
        if self.overlay:
            with self.lock:state=dict(self.snapshot)
            lines=self.help_text.splitlines() if self.overlay=='help' else ['Session status']+[f'{k}: {v}' for k,v in state.items()]+['Press any key to return']
            self._write('\x1b[H'+'\n'.join('\x1b[2K'+line[:columns-1] for line in lines[:rows-1])+'\x1b[J')
        elif self.command_line or self.confirm:
            text=self._prompt()
            self._write(f'\x1b[1;{rows-1}r\x1b[{rows};1H\x1b[2K'+text[-(columns-1):])
            self._prompt_visible=True
        elif self._prompt_visible:
            # Only touch the bottom row if we actually reserved it. When the
            # command line was never opened, stdout must behave like a plain
            # sequential log, including its final session summary.
            self._write(f'\x1b[r\x1b[{rows};1H\x1b[2K\n')
            self._prompt_visible=False
    def _message(self,text):
        if not self.command_line and not self.confirm:
            self._write(text+'\n')
            return
        _,rows=shutil.get_terminal_size((80,24))
        row=max(1,rows-1) if self.command_line or self.confirm else rows
        self._write(f'\x1b[{row};1H\x1b[2K'+text+'\n')
    def _run(self):
        alt=False;last_render='';last_status=0
        try:
            while not self.stop_event.is_set():
                key=self._read_key()
                # Swallow ANSI key sequences rather than inserting arrow codes.
                if self._escape=='start':
                    self._escape='sequence' if key in ('[','O') else False
                    if self._escape:key=''
                elif self._escape=='sequence':
                    if not key or key.isalpha() or key=='~':self._escape=False
                    key=''
                elif key=='\x1b':self._escape='start'
                before=self.overlay
                self.feed_key(key)
                if before and not self.overlay:
                    self._write('\x1b[?1049l');alt=False
                for _ in range(128):
                    try:kind,text,essential=self.output.get_nowait()
                    except queue.Empty:break
                    if kind=='page':
                        self.overlay=text
                        if not alt:self._write('\x1b[?1049h\x1b[2J');alt=True
                    elif self.overlay and essential:
                        self.overlay=None
                        if alt:self._write('\x1b[?1049l');alt=False
                        self._message(text);last_render=None
                    elif self.overlay or (self.text and not essential):
                        if self.echo or essential:
                            with self.lock:self.hidden+=1
                    elif self.echo or essential:self._message(text);last_render=None
                if not self.overlay and not self.text:
                    with self.lock:hidden=self.hidden;self.hidden=0
                    if hidden:
                        self._message(f'{hidden} session messages hidden while input/overlay was active; see session logs.')
                        last_render=None
                state=(self.overlay,self.command_line,self.confirm,self.text,self.echo,self.snapshot.get('Cycle',0),shutil.get_terminal_size())
                if state!=last_render or self.overlay=='status' and time.monotonic()-last_status>.5:
                    self._draw();last_render=state;last_status=time.monotonic()
        except (OSError,ValueError) as exc:
            # Capture is unaffected by a lost terminal.
            self.enabled=False
        finally:
            if alt:self._write('\x1b[?1049l')
            if alt or self._prompt_visible:
                # Resetting the scroll region also homes the cursor. Position
                # it afterwards, on the main screen, before returning to stdout.
                _,rows=shutil.get_terminal_size((80,24))
                self._write(f'\x1b[r\x1b[{max(rows,4)};1H\x1b[2K\x1b[?25h\n')
                self._prompt_visible=False
    def close(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=1)
        if self.original is not None:
            if os.name=='nt':
                import ctypes
                ctypes.windll.kernel32.SetConsoleMode(*self.original)
            else:
                import termios
                termios.tcsetattr(sys.stdin.fileno(),termios.TCSANOW,self.original)
            self.original=None
        self.enabled=False
