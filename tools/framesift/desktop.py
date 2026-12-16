"""Double-click for the GUI, or pass --demo and --report for automated runs."""
import sys
from multiprocessing import freeze_support


if __name__ == "__main__":
    freeze_support()
    if len(sys.argv) > 1:
        from framesift.windows import main
    else:
        from framesift.wingui import main
    main()
