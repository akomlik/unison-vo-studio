"""
CLI entrypoint (`unison-vo`) for Universal Unison Diction & Voice-Over Studio.
"""

from __future__ import annotations

import argparse
import webbrowser
from pathlib import Path
from typing import Optional

from unison_vo_studio.server import serve_studio


def main(argv: Optional[list[str]] = None) -> None:
    p = argparse.ArgumentParser(
        prog="unison-vo",
        description="Universal folder-centric Unison Diction & Voice-Over Karaoke Booth",
    )
    p.add_argument("--folder", type=str, default="", help="Initial script or project folder to open")
    p.add_argument("--port", type=int, default=8765, help="Local HTTP port (default: 8765)")
    p.add_argument("--open-browser", action="store_true", help="Open default browser tab on launch")
    args = p.parse_args(argv)

    init_dir = Path(args.folder).expanduser().resolve() if args.folder else None
    if args.open_browser:
        webbrowser.open(f"http://127.0.0.1:{args.port}/")
    serve_studio(port=args.port, initial_folder=init_dir)


if __name__ == "__main__":
    main()
