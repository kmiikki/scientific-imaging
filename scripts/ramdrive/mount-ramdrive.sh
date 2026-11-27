#!/usr/bin/env bash
# Generic Linux tmpfs RAM drive helper.
set -Eeuo pipefail

MOUNTPOINT="${RAMDRIVE_MOUNTPOINT:-/mnt/ram}"
SIZE="${1:-4G}"
SOURCE_NAME="ramdrive"

usage() {
    echo "Usage: $(basename "$0") [SIZE]" >&2
    echo "Example: $(basename "$0") 8G" >&2
    echo "Optional: RAMDRIVE_MOUNTPOINT=/mnt/ramdrive" >&2
}

if (( EUID == 0 )); then
    echo 'ERROR: Run as a regular user; the script uses sudo where needed.' >&2
    exit 1
fi
if (( $# > 1 )) || [[ ! "$SIZE" =~ ^[1-9][0-9]*([KkMmGgTtPp])?$ ]]; then
    echo "ERROR: Invalid RAM drive size: $SIZE" >&2
    usage
    exit 2
fi
if [[ "$MOUNTPOINT" != /* || "$MOUNTPOINT" == / || "$MOUNTPOINT" == *$'\n'* || "$MOUNTPOINT" == *:* || "$MOUNTPOINT" == *','* ]]; then
    echo 'ERROR: Mountpoint must be an absolute, non-root directory without mount-option delimiters.' >&2
    exit 2
fi
if [[ -L "$MOUNTPOINT" ]]; then
    echo "ERROR: Refusing a symbolic-link mountpoint: $MOUNTPOINT" >&2
    exit 1
fi
# Prevent relative components or ambiguous paths. Parent directories should be trusted.
if [[ "$(realpath -m -- "$MOUNTPOINT")" != "$MOUNTPOINT" ]]; then
    echo "ERROR: Use a normalized absolute mountpoint: $MOUNTPOINT" >&2
    exit 2
fi

uid_num="$(id -u)"
gid_num="$(id -g)"

if mountpoint -q -- "$MOUNTPOINT"; then
    fstype="$(findmnt -rn --mountpoint "$MOUNTPOINT" -o FSTYPE)"
    source="$(findmnt -rn --mountpoint "$MOUNTPOINT" -o SOURCE)"
    if [[ "$fstype" != tmpfs || "$source" != "$SOURCE_NAME" ]]; then
        echo "ERROR: $MOUNTPOINT is already mounted ($source, $fstype); refusing to modify it." >&2
        exit 1
    fi
    echo "Already mounted: $MOUNTPOINT"
    findmnt --mountpoint "$MOUNTPOINT"
    df -hT -- "$MOUNTPOINT"
    exit 0
fi
if [[ -e "$MOUNTPOINT" && ! -d "$MOUNTPOINT" ]]; then
    echo "ERROR: Mountpoint exists but is not a directory: $MOUNTPOINT" >&2
    exit 1
fi
# A new mountpoint must be empty to avoid hiding files on its backing disk.
if [[ -d "$MOUNTPOINT" ]] && [[ -n "$(find "$MOUNTPOINT" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
    echo "ERROR: $MOUNTPOINT is not empty; refusing to hide existing files." >&2
    exit 1
fi

echo "Mounting $SIZE tmpfs RAM drive at $MOUNTPOINT for UID:GID $uid_num:$gid_num"
sudo install -d -m 0755 -- "$MOUNTPOINT"
# Check again after elevation in case the directory changed.
if mountpoint -q -- "$MOUNTPOINT" || [[ -L "$MOUNTPOINT" ]] || [[ -n "$(find "$MOUNTPOINT" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
    echo 'ERROR: Mountpoint changed or is not empty; aborting.' >&2
    exit 1
fi
sudo mount -t tmpfs \
    -o "size=${SIZE},uid=${uid_num},gid=${gid_num},mode=0755,noatime,nosuid,nodev" \
    "$SOURCE_NAME" "$MOUNTPOINT"

fstype="$(findmnt -rn --mountpoint "$MOUNTPOINT" -o FSTYPE)"
source="$(findmnt -rn --mountpoint "$MOUNTPOINT" -o SOURCE)"
if [[ "$fstype" != tmpfs || "$source" != "$SOURCE_NAME" ]]; then
    echo 'ERROR: Mounted filesystem does not match expected RAM drive.' >&2
    exit 1
fi
findmnt --mountpoint "$MOUNTPOINT"
df -hT -- "$MOUNTPOINT"
ls -ld -- "$MOUNTPOINT"
echo 'WARNING: tmpfs contents are volatile. Save important results to persistent storage.'
