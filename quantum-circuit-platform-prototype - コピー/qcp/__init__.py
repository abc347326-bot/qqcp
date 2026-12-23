"""qcp -- client for the quantum circuit platform.

    import qcp
    qc = qcp.load("circuit_id", framework="qiskit")
"""
from .client import dataset, load, search

__all__ = ["load", "search", "dataset"]
__version__ = "0.2.0"
