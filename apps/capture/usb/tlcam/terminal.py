"""Timelapse command grammar/help adapter for the shared terminal."""
import time
from capture_common.terminal import Terminal as SharedTerminal
from tlcam.events import parse_command, RuntimeEvent

HELP='''tlcam-usb live commands

Timing:   interval SEC | pause | resume | capture
Camera:   exposure/exp MS|auto [s|ns]
          gain VALUE|auto [s|ns] | ct K|auto [s|ns]
          awb | rgain VALUE [s|ns] | bgain VALUE [s|ns]
Motion:   motion INTERVAL [end=TIME] [hold=SEC]
          [return=previous|none] | motion off
Output:   digits N  (increase only)
Display:  echo [on|off] | preview on|off
          preview view follow|fov|roi | preview fps VALUE | preview width PIXELS | preview status
Program:  camera-program load FILE | start | pause | resume | stop | status
Trigger:  trigger NAME (manual canonical trigger)
Session:  status [verbose] | quit (confirmation)
Help:     help | ?

s = settle; ns = no settle; omitted = current default
TAB = open/close empty command line; Esc = clear input
Press any key to return'''


class Terminal(SharedTerminal):
    def __init__(self,enabled,*,stream=None,reader=None):
        self.program_context=None
        super().__init__(enabled,parse_command=self._parse,
                         quit_event=lambda: RuntimeEvent('quit',text='quit confirmed'),
                         help_text=HELP,stream=stream,reader=reader)

    def set_program_context(self, context):
        # Owner publishes one immutable tuple; the input thread only reads it.
        self.program_context=context

    def _parse(self, line):
        event=parse_command(line)
        if event and event.action=='trigger':
            return RuntimeEvent(event.action,dict(event.data,program_context=self.program_context,
                received_monotonic_ns=time.perf_counter_ns()),event.source,event.text)
        return event
