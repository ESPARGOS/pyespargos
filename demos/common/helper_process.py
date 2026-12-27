"""One helper process for heavy computations next to the window."""

import multiprocessing
import os
import threading
from concurrent.futures import ProcessPoolExecutor


def _end_with_demo():
    # A killed demo cannot stop its helper, which would then wait for work forever
    demo = multiprocessing.parent_process()
    threading.Thread(target=lambda: (demo.join(), os._exit(1)), daemon=True).start()


def helper_process():
    return ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"), initializer=_end_with_demo)
