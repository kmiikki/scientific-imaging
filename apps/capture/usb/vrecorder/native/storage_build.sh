#!/bin/sh
# Experimental helper only. Never overwrite packet_bridge / ffv1_crc.
set -eu
[ "$#" -eq 1 ] || { echo 'usage: storage_build.sh OWNED_BUILD_DIRECTORY' >&2; exit 2; }
storage_src=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
[ -d "$1" ] || { echo 'build directory must already exist' >&2; exit 2; }
storage_out=$(CDPATH= cd -- "$1" && pwd)
[ "$storage_out" != "$storage_src" ] || { echo 'use a separate build directory' >&2; exit 2; }
[ ! -e "$storage_out/storage_native" ] || { echo 'refusing to overwrite helper; choose a new build directory' >&2; exit 2; }
storage_libdir=$(pkg-config --variable=libdir libavformat)
cc -std=c11 -D_POSIX_C_SOURCE=200809L -O2 -Wall -Wextra -Wno-misleading-indentation "$storage_src/storage_native.c" -o "$storage_out/storage_native" $(pkg-config --cflags --libs libavformat libavcodec libavutil libswscale) -Wl,-rpath,"$storage_libdir"
