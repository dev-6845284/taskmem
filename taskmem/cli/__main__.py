"""`python -m taskmem.cli`: the same as `tm` (tm-route runs it with the interpreter it runs in)."""
import sys

from . import main

sys.exit(main())
