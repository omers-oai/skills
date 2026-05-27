#!/usr/bin/env python3
"""Compatibility wrapper for android_viewer."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from android_viewer import main

if __name__ == "__main__":
    main(default_backend="local")
