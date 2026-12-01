"""Versioned IPv4-only fixture for the frozen structured probe worker.

Disabling the IPv6 availability flag skips urllib3's import-time IPv6 bind
probe. Every original socket guard remains active throughout import and test
execution. This fixture is scoped to the declared literal IPv4 inputs.
"""
import socket

if __package__:
    from . import structured_probe_worker as worker
else:
    import structured_probe_worker as worker


_ORIGINAL_RUN_PROBE = worker.run_probe


def run_probe(checkout, tests, function):
    original_has_ipv6 = socket.has_ipv6
    socket.has_ipv6 = False
    try:
        result = _ORIGINAL_RUN_PROBE(checkout, tests, function)
    finally:
        socket.has_ipv6 = original_has_ipv6
    result["fixture_policy"] = {
        "name": "ipv4_only_disable_import_time_ipv6_probe",
        "reason": "Declared literal IPv4 inputs do not require an IPv6 bind feature probe.",
        "socket_has_ipv6_original": original_has_ipv6,
        "socket_has_ipv6_during_probe": False,
        "socket_has_ipv6_restored": socket.has_ipv6 == original_has_ipv6,
        "network_guards": "All frozen worker socket guards remain active and unchanged.",
    }
    return result


def main():
    previous_run_probe = worker.run_probe
    worker.run_probe = run_probe
    try:
        return worker.main()
    finally:
        worker.run_probe = previous_run_probe


if __name__ == "__main__":
    raise SystemExit(main())
