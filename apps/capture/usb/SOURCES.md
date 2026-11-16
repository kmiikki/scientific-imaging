# Bundled source provenance

The bundled helper modules are the user-provided sources reviewed for this project.
No files in the original camera project were modified.

| Bundled file | Original | Original SHA-256 | Local changes |
|---|---|---|---|
| camera_shared/camera_common.py | camera_common(2).py | 4e9ab50e013cbe4d4018bc15a97e4d91d5b771793f4130034e6a2abb83b994d7 | One ROI import changed to shared-package. |
| camera_shared/roi_common.py | roi_common(7).py | 0e8f0e50a7ee908ab281d12aa62d6ee07b7bcadee60466f3d6ab3ff97d441867 | Relocated; algorithm unchanged. |
| capture_common/schedule/model.py + semantics.py | schedule_model.py | a11204bf9ca679739f5a0b26cdd6bd460ff159a20274033d96cc52e0f5fdb5a6 | Split model/semantics without algorithm changes. |
| camera_shared/backends/usb/camera_usb.py | camera_usb(6).py | 5d90113f33d240ebd95690e2499dc896a90e4f38d3e8fa69e9fee01b0a118f45 | Windows imports changed to shared-package. |
| camera_shared/backends/usb/camera_usb_windows.py | camera_usb_windows(1).py | 4093964fb5ca3f9e9ebb9e4f5dfd15eabd42a0bc76334cc3022dbac655c98e17 | Relocated; algorithm unchanged. |
| camera_shared/backends/usb/camera_capture_usb.py | camera_capture_usb.py | 9e749511fea47e59335e12452f8527fae3fb80d8b14ecbc38aa73026b9bd4b75 | Shared-package import; optional guarded LifeCam exposure profile; ordinary conversion and stream policy retained. |
| camera_shared/camera_preview.py | camera_preview.py | 6005ed9e2b65cd803c048651f6c3dfd1c51ef7e0f91b57e8d5d053339e37d857 | Relocated; crop/transform/fit helpers used. |
| camera_shared/camera_session.py | camera_session.py | 5e0f72537067d22aab6af444d58e5ee26ff0054df7ece5056d3891fa1e03843d | Common import changed to shared-package; only encode_image is used. |
| capture_common/logfile.py | logfile(7).py | cd050a760152828bd39379d1b36895948299b93946d9d58fcb1c5db0b15c85c1 | DataLog registry keyed by path instead of timestamp; optional exclusive creation; CSV list rows use csv.writer; safe destructor. Legacy string writes and other classes retained. |

All production CSV files, including events/errors, use DataLog list rows and CSV quoting. The legacy ErrorLog/EventLog string assemblers are not used.

The original SHA-256 values identify the supplied upstream sources, not the relocated files. Version 0.5.0 adjusts imports to the new packages; no copies remain under tlcam/vendor.

Version 0.5.5 adds exposure_quirks.py from the user's confirmed LifeCam Studio
Linux/V4L2 findings: canonical `10000 >> n` settings, bad neighboring values,
and usbmon SET_CUR/GET_CUR verification. No vendor-XU assumptions or Windows
exposure changes are introduced. The Windows flag issue is recorded separately
in README.md.

## Shared helper consolidation (2026-10-09)

Reviewed schedule_editor_v1, schedule_editor_v1_12 and latest v1_14. The existing
model matched v1_14 byte for byte. Editor v1_12 and v1_14 engine code was identical;
v1_14 retains improved motion-overlap diagnostics in the model.

| New location | Supplied source (v1_14) | SHA-256 | Changes |
| --- | --- | --- | --- |
| capture_common/schedule/editor.py | schedule_editor.py | fab2988cf5ce34d85d04825e32fa3c05987454f5a4776a41f7be95af0bebc92f | Relative imports; co-located existing CLI. |
| capture_common/schedule/editor.py (CLI) | schedule-edit.py | 88b0c59f76197dbcf80e72fcb78c009c9d85d76a93f0496ff1948e8c2ea0dd61 | Module launch examples; no wrapper. |
| capture_common/schedule/csvio.py | schedule_csv.py | 1edbf50617ea32aaac708b7a75f1b7ba0720cdcc37d447870e37d47dd6c07491 | Relative imports; added unchanged strict tlcam CSV transport. |
| capture_common/schedule/terminal_ui.py | terminal_ui.py | a7e66c83a4dc5c8eec8257c44d25298f46607c79952c266327981e430e4689a9 | No algorithm changes. |

Generic prompts/number formatting, JSON reading and clock fractions were moved
from tlcam; path_text/Reporter moved from camera_session. See CAPTURE_COMMON.md
for exact ownership. Camera-specific merge/backend/control/ROI code is unchanged.

## License scope

The copyright holders have authorized MIT distribution of the project-owned
source portions listed here. Preserve existing author/copyright notices.
Separately licensed libraries and upstream source retain their own licenses;
see [third-party notices](../../../THIRD_PARTY_NOTICES.md).
