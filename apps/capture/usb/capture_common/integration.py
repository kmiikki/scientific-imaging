"""Standalone integration placeholder; no network transport or worker is started."""
class NullIntegration:
    def start_session(self, session): pass
    def submit_capture(self, capture): pass
    def submit_event(self, event): pass
    def end_session(self, summary): pass
