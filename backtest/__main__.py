"""python -m backtest health: see backtest.health (a run is python -m backtest.run)."""

import sys

from backtest.health import main

if __name__ == "__main__":
    sys.exit(main())
