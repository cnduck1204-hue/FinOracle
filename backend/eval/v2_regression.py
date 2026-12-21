"""Run the local suite with real IP connections and paid experiment flags disabled."""

import os
import socket
import sys


def no_network(event, args):
    if event == "socket.connect" and args[0].family in (
        socket.AF_INET,
        socket.AF_INET6,
    ):
        raise RuntimeError("offline regression attempted an IP connection")


if __name__ == "__main__":
    os.environ.pop("FIN_STUDY_JOINT", None)
    sys.addaudithook(no_network)
    import pytest

    raise SystemExit(
        pytest.main(
            [
                "-q",
                "--tb=short",
                "tests",
                "eval/study_audit_budget.py",
                "eval/study_joint.py",
                "eval/study_match_test.py",
                "eval/study_perf_lab.py",
                "eval/v2_audit_stream.py",
                "eval/v2_audit.py",
                "eval/v2_live_replay.py",
            ]
        )
    )
