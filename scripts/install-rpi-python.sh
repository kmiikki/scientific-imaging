#!/usr/bin/env bash
set -euo pipefail

# Stage standalone Raspberry Pi Python entrypoints for packaging and tests.
# For managed installation, use ../install.sh from the repository root.
# An explicit absolute prefix keeps staging checks separate from /opt.
if [[ $# -ne 1 || "$1" != /* ]]; then
    echo "Usage: $0 ABSOLUTE_INSTALL_ROOT" >&2
    echo "For managed installation, run ./install.sh from the repository root." >&2
    exit 2
fi

source_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
install_root="$1"
install -d "$install_root" "$install_root/camera_shared" \
    "$install_root/capture_common" "$install_root/rpi_preview" "$install_root/rpi_still" \
    "$install_root/rpi_awb" "$install_root/rpi_timelapse" "$install_root/tlcam" \
    "$install_root/rpi_vrecorder_le" "$install_root/vrecorder"

install -m 0755 "$source_root/apps/capture/rpi/campreview-rpi.py" \
    "$install_root/campreview-rpi.py"
install -m 0755 "$source_root/apps/calibration/exposure/autoexp-rpi.py" \
    "$install_root/autoexp-rpi.py"
install -m 0755 "$source_root/apps/capture/rpi/camera-rpi.py" \
    "$install_root/camera-rpi.py"
install -m 0755 "$source_root/apps/capture/rpi/tlcam-rpi.py" \
    "$install_root/tlcam-rpi.py"
install -m 0755 "$source_root/apps/capture/rpi/vrecorder-le-rpi.py" \
    "$install_root/vrecorder-le-rpi.py"
install -m 0755 "$source_root/apps/calibration/awb/awbgains-rpi.py" \
    "$install_root/awbgains-rpi.py"
install -m 0755 "$source_root/apps/calibration/focus/roi-sharpness-rpi.py" \
    "$install_root/roi-sharpness-rpi.py"
install -m 0755 "$source_root/apps/roi/editor/roi-camera-rpi.py" \
    "$install_root/roi-camera-rpi.py"
for helper in rpi_still_deps.py rpi_still_backend.py rpi_still_storage.py; do
    install -m 0644 "$source_root/apps/capture/rpi/rpi_still/$helper" \
        "$install_root/rpi_still/$helper"
done
install -m 0644 "$source_root/shared/usb-tools/camera_tests_10/camera_defaults.py" \
    "$install_root/rpi_still/camera_defaults.py"
for helper in preview_backend.py preview_geometry.py preview_deps.py; do
    install -m 0644 "$source_root/apps/capture/rpi/rpi_preview/$helper" \
        "$install_root/rpi_preview/$helper"
done
install -m 0644 "$source_root/apps/roi/editor/roi-select.py" \
    "$install_root/rpi_preview/roi-select.py"
for helper in awb_optimizer.py awb_roi_shared.py awb_runtime.py awb_analysis.py \
    awb_preview.py awb_measurement.py awb_images.py; do
    install -m 0644 "$source_root/apps/calibration/awb/$helper" \
        "$install_root/rpi_awb/$helper"
done
for helper in __init__.py deps.py motion.py preview.py storage.py; do
    install -m 0644 "$source_root/apps/capture/rpi/rpi_timelapse/$helper" \
        "$install_root/rpi_timelapse/$helper"
done
for helper in __init__.py scheduler.py capture_timing.py schedule.py; do
    install -m 0644 "$source_root/apps/capture/usb/tlcam/$helper" \
        "$install_root/tlcam/$helper"
done
for helper in __init__.py recording.py preview.py; do
    install -m 0644 "$source_root/apps/capture/rpi/rpi_vrecorder_le/$helper" \
        "$install_root/rpi_vrecorder_le/$helper"
done
for helper in __init__.py le.py runtime.py finalization.py le_process.py \
    le_startup.py le_spatial.py spatial.py le_preview.py preview.py \
    video_config.py integrity.py config.py; do
    install -m 0644 "$source_root/apps/capture/usb/vrecorder/$helper" \
        "$install_root/vrecorder/$helper"
done
install -m 0644 "$source_root/apps/capture/rpi/rpi_still/__init__.py" \
    "$install_root/rpi_still/__init__.py"
install -m 0644 "$source_root/apps/capture/rpi/rpi_preview/__init__.py" \
    "$install_root/rpi_preview/__init__.py"
for helper in camera_common.py camera_rpi.py cli_input.py roi_common.py; do
    install -m 0644 "$source_root/shared/usb-tools/camera_tests_10/$helper" \
        "$install_root/rpi_preview/$helper"
done
rsync -a -m --include='*/' --include='*.py' \
    --include='/shortcut_fonts/Inter-Regular.otf' --include='/shortcut_fonts/Inter-SemiBold.otf' \
    --include='/shortcut_fonts/OFL' --exclude='*' \
    "$source_root/apps/capture/usb/camera_shared/" "$install_root/camera_shared/"
rsync -a -m --include='*/' --include='*.py' --exclude='*' \
    "$source_root/apps/capture/usb/capture_common/" "$install_root/capture_common/"
echo "Installed RPi Python programs and helpers to $install_root"
