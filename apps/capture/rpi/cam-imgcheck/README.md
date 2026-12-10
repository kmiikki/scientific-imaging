# Cam-imgcheck v0.2.1

A Raspberry Pi CSI tool for checking exposure settings and still-image brightness.
See [launching, dependencies and tests](../../../../docs/cam-imgcheck/README.md).

`source/` contains the SPi-maintained application based on the imported v0.1.2 archive.
The original archive SHA-256 and file inventory are in the [import report](../../../../docs/testing/CAM_IMGCHECK_IMPORT.md).
The [changelog](source/docs/cam-imgcheck/MUUTOKSET.md) describes the version changes.
Its original internal `apps/` layout is retained. The launcher locates this tree
relative to itself and preserves the user's working directory, without another
Python packaging system.

Do not replace the repository's shared modules with this bundle's versions.
Still capture, ROI timing, focus and atomic publication differ. The bundled
autoexp is an application reference, not a replacement for the current top-level
autoexp. Preserve this application's source/profile checksums when maintaining it.
