#!/usr/bin/env python3
"""Prumo installer — compatibility shim.

The installer now lives in the prumo package (pip install prumo-ai,
then `prumo install <target>`). Running this file directly from a source
checkout still works exactly as before: `python install.py <target>`.
"""

from prumo.cli import main

if __name__ == "__main__":
    main()
