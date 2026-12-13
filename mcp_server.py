#!/usr/bin/env python3
"""Launcher for installs that point at this file, e.g. ``python mcp_server.py`` in opencode.json.

The server itself lives in the ``comfyui_mcp`` package. Installing the package also provides a
``comfyui-mcp`` console script that does the same as running this file.
"""
from comfyui_mcp import main

if __name__ == "__main__":
    main()
