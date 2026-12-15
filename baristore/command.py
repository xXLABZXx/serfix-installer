#!/usr/bin/env python3
"""The `serfix` command. install.sh copies this file to
~/Documents/bin/serfix (a-Shell looks for commands in ~/Documents/bin and
runs a file with `#!` through the interpreter it names); it runs the store
installed in ~/Documents/.serfix/app."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".serfix", "app"))

from baristore import launcher  # noqa: E402

sys.exit(launcher.run(sys.argv[1:]))
