#!/usr/bin/env python3
import glob
import os
import sys

root = os.path.dirname(os.path.abspath(__file__))
for pattern in (
    os.path.join(root, ".local", "lib", "python*", "site-packages"),
    os.path.join(os.path.expanduser("~"), ".local", "lib", "python*", "site-packages"),
):
    for path in glob.glob(pattern):
        if path not in sys.path:
            sys.path.insert(0, path)

from bot import poll_loop

if __name__ == "__main__":
    poll_loop()
