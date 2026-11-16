import pytest


@pytest.fixture
def finalization_ready_fixture(monkeypatch):
    """Isolate legacy finalization/anomaly tests; real readiness has its own suite.

    The first key packet AFTER observation 0 opens the gate (packet 12).
    Synthetic duplicate/gap events are deliberately placed after that boundary.
    """
    from vrecorder.le_startup import Stability
    monkeypatch.setattr(Stability, 'add', lambda self, pts, observed: {'fixture': 'finalization-only'})


@pytest.fixture
def ext4_filesystem(tmp_path):
    """Require the actual filesystem used by the ext4 publication contract."""
    import os
    from vrecorder import storage_publication as publication
    fd = publication.secure_dir(tmp_path)
    try:
        try:
            publication.filesystem(fd)
        except publication.Blocked as exc:
            if str(exc) != 'UNSUPPORTED_FILESYSTEM':
                raise
            pytest.skip('requires actual Linux/ext4 publication filesystem; current test directory is unsupported')
    finally:
        os.close(fd)
