#!/usr/bin/env bash
# Safely unmount the generic RAM drive created by mount-ramdrive.sh.
set -Eeuo pipefail

MOUNTPOINT="${RAMDRIVE_MOUNTPOINT:-/mnt/ram}"
SOURCE_NAME="ramdrive"

if (( EUID == 0 )); then
    echo 'ERROR: Run as a regular user; the script uses sudo where needed.' >&2
    exit 1
fi
if (( $# != 0 )); then
    echo "Usage: $(basename "$0") (set RAMDRIVE_MOUNTPOINT to override /mnt/ram)" >&2
    exit 2
fi
if [[ "$MOUNTPOINT" != /* || "$MOUNTPOINT" == / || -L "$MOUNTPOINT" || "$(realpath -m -- "$MOUNTPOINT")" != "$MOUNTPOINT" ]]; then
    echo 'ERROR: Invalid or symbolic-link mountpoint.' >&2
    exit 2
fi
if ! mountpoint -q -- "$MOUNTPOINT"; then
    echo "Already unmounted: $MOUNTPOINT"
    exit 0
fi
fstype="$(findmnt -rn --mountpoint "$MOUNTPOINT" -o FSTYPE)"
source="$(findmnt -rn --mountpoint "$MOUNTPOINT" -o SOURCE)"
if [[ "$fstype" != tmpfs || "$source" != "$SOURCE_NAME" ]]; then
    echo "ERROR: Refusing to unmount another filesystem ($source, $fstype)." >&2
    exit 1
fi

findmnt --mountpoint "$MOUNTPOINT"
df -hT -- "$MOUNTPOINT"
echo 'Processes referencing this RAM drive (if any):'
if command -v fuser >/dev/null 2>&1; then
    sudo fuser -vm -- "$MOUNTPOINT" || true
else
    echo 'fuser is unavailable.'
fi
printf '\nWARNING: Unmounting will discard all data stored on this tmpfs.\n'
read -r -p 'Have you saved important files elsewhere? Type yes to unmount [yes/NO]: ' answer
if [[ "$answer" != yes ]]; then
    echo 'Cancelled; RAM drive remains mounted.'
    exit 1
fi
# Re-check mount identity before detaching it.
if [[ "$(findmnt -rn --mountpoint "$MOUNTPOINT" -o FSTYPE)" != tmpfs || "$(findmnt -rn --mountpoint "$MOUNTPOINT" -o SOURCE)" != "$SOURCE_NAME" ]]; then
    echo 'ERROR: RAM drive changed; refusing to unmount.' >&2
    exit 1
fi
sudo umount -- "$MOUNTPOINT"
echo "Unmounted: $MOUNTPOINT"
