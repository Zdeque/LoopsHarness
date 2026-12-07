#!/usr/bin/env python3
"""LOOPS harness installer — compatibility shim.

The installer now lives in the loops_harness package (pip install loops-harness,
then `loops install <target>`). Running this file directly from a source
checkout still works exactly as before: `python install.py <target>`.
"""

from loops_harness.cli import main

if __name__ == "__main__":
    main()
