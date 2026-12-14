import logging
import os
import sys

from .application import PostcastApplication


def main(argv=None):
    if argv is None:
        argv = sys.argv
    level = logging.DEBUG if os.environ.get("POSTCAST_DEBUG") else logging.WARNING
    logging.basicConfig(
        level=level,
        format="%(levelname)s %(name)s: %(message)s",
    )
    app = PostcastApplication()
    return app.run(argv)


if __name__ == "__main__":
    sys.exit(main())
