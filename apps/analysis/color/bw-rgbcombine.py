#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2020 Kim Miikki
from rgb_channels import main

if __name__ == "__main__":
    raise SystemExit(main("bw-rgbcombine", combine=True, planes=True))
