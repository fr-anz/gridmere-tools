#!/usr/bin/env python3
"""Launch Gridmere Fisher from the source tree."""
import sys

from gridmere_fisher.__main__ import main


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
