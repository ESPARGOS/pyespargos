"""Shared common demo components; import the modules you need."""

import os

# The demos run many small array computations per frame. The worker threads of the math library
# keep spinning between them, which occupies several processor cores without making anything
# faster. One thread is quicker for these sizes. A value set in the environment takes precedence.
MATH_THREAD_VARIABLES = ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS")
_requested = {name: os.environ[name] for name in MATH_THREAD_VARIABLES if name in os.environ}
for _name in MATH_THREAD_VARIABLES:
    os.environ.setdefault(_name, "1")


def limit_math_threads():
    """Apply the one-thread default to a math library that was loaded before the variables were set."""
    if _requested:
        return
    try:
        import threadpoolctl

        threadpoolctl.threadpool_limits(1)
        return
    except ImportError:
        pass
    import ctypes

    try:
        with open("/proc/self/maps") as maps:
            libraries = {fields[-1] for fields in map(str.split, maps) if len(fields) >= 6 and "openblas" in os.path.basename(fields[-1]).lower()}
    except OSError:
        return
    for path in libraries:
        try:
            library = ctypes.CDLL(path)
        except OSError:
            continue
        for symbol in ("scipy_openblas_set_num_threads64_", "scipy_openblas_set_num_threads", "openblas_set_num_threads64_", "openblas_set_num_threads"):
            if hasattr(library, symbol):
                getattr(library, symbol)(1)
                break
