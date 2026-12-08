"""Entry point: `python -m ytdlp_studio`, the `yt-dlp-studio` command and the Windows .exe."""

import sys


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    from . import __version__

    if "--version" in argv:
        print(f"yt-dlp Studio {__version__}")
        return 0

    from . import osutil

    osutil.prepare_process()
    smoke = "--smoke-test" in argv
    if not smoke and "--skip-setup" not in argv:
        from . import deps

        deps.ensure_dependencies(force="--repair" in argv)

    from .app import App

    app = App(smoke_test=smoke)
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
