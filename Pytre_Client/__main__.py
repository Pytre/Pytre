if __name__ == "__main__":
    import argparse
    import multiprocessing
    import sys

    if getattr(sys, "frozen", False):
        multiprocessing.freeze_support()

    multiprocessing.set_start_method("spawn", force=True)

    from Pytre_Client.app import app_start  # import after managing multiprocess for it to work when frozen
    from Pytre_Core.about import APP_NAME
    from Pytre_Core.context import AppMode

    parser = argparse.ArgumentParser(prog=APP_NAME)

    # fmt: off
    # ruff: disable[E501] - one line per option, its help included
    parser.add_argument("--init-hybrid", action="store_true", help="create the shared settings database next to the application if it doesn't exist yet")
    parser.add_argument("--startup-check", action="store_true", help=argparse.SUPPRESS)  # Run by the updater on a downloaded version before swapping it in
    # ruff: enable[E501]
    # fmt: on

    args, _unknown = parser.parse_known_args()
    if args.startup_check:
        sys.exit(0)

    app_start(AppMode.HYBRID if args.init_hybrid else None)  # None: mode detected from the settings database
