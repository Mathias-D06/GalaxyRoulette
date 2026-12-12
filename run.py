"""Galaxy Roulette: a tray companion that pops up beside GOG Galaxy and picks a game for you.

    python run.py             start in the tray (a second launch shows the popup)
    python run.py --selftest  check the library, filters, Galaxy and theme, print, exit (0 = ok)
    python run.py --quit      ask any running copy (active or dormant) to quit cleanly
"""
import sys

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        from galaxy_roulette.selftest import main
        sys.exit(main())
    if "--quit" in sys.argv:
        from galaxy_roulette.tray import request_quit
        sys.exit(0 if request_quit() else 1)
    from galaxy_roulette.app import run
    sys.exit(run(sys.argv))
