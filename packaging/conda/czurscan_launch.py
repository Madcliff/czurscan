"""The czurscan command: hands over to the app's own launcher."""
import os
import runpy
import sys


def main():
    app = os.path.join(sys.prefix, "share", "czurscan", "app", "launch.py")
    sys.argv[0] = app
    runpy.run_path(app, run_name="__main__")
