"""Galaxy Roulette: a tray companion that pops up beside GOG Galaxy and picks a game for you.

    python run.py             start in the tray (a second launch shows the popup)
    python run.py --selftest  check the library, filters, Galaxy and theme, print, exit (0 = ok)
"""
import sys

if __name__ == "__main__":
    if "--selftest" in sys.argv:
        from galaxy_roulette.selftest import main
        sys.exit(main())
    from galaxy_roulette.app import run
    sys.exit(run(sys.argv))
