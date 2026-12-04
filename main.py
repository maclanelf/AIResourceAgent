import sys


def _run_cli() -> None:
    from aira.cli import main

    raise SystemExit(main())


if __name__ == "__main__":
    if len(sys.argv) == 1:
        from aira.gui.app import main as gui_main

        gui_main()
    else:
        _run_cli()
