"""Start the SRM ANPR desktop app from source (also the PyInstaller entry point)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from app.desktop.launcher import main

    sys.exit(main())
