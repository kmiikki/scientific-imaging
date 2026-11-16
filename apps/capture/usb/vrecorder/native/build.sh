#!/bin/sh
set -eu
cd "$(dirname "$0")"
# Use installed pkg-config libraries and embed their actual runtime directory.
# PATH may select either system or conda pkg-config; never rely on cv2's LD_LIBRARY_PATH.
bridge_libdir=$(pkg-config --variable=libdir libavformat)
cc -std=c11 -O2 -Wall -Wextra packet_bridge.c -o packet_bridge $(pkg-config --cflags --libs libavformat libavcodec libavutil) -Wl,-rpath,"$bridge_libdir"
cc -std=c11 -O2 -Wall -Wextra ffv1_crc.c -o ffv1_crc $(pkg-config --cflags --libs libavformat libavcodec libavutil) -Wl,-rpath,"$bridge_libdir"
