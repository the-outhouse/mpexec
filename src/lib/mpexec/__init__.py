from .caps import NONE, PARALLEL, TIMESLICED, Capabilities, probe
from .executor import AUTO, INLINE, THREAD, Executor, QueueFull
from .job import Job

__version__ = "0.1.1"

__all__ = [
    "AUTO", "INLINE", "THREAD", "Executor", "Job", "QueueFull",
    "Capabilities", "probe", "PARALLEL", "TIMESLICED", "NONE",
]
