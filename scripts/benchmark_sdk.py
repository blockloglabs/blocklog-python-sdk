"""Measure local SDK overhead without network calls."""

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from blocklog import BlocklogClient, BlocklogConfig
from blocklog.signing.ed25519 import generate_keypair, sign_ed25519, verify_ed25519


def measure(function, count):
    samples = []
    started = perf_counter_ns()
    for _ in range(count):
        before = perf_counter_ns()
        function()
        samples.append((perf_counter_ns() - before) / 1_000_000)
    elapsed = (perf_counter_ns() - started) / 1_000_000_000
    return {
        "count": count,
        "median_ms": round(statistics.median(samples), 4),
        "p95_ms": round(sorted(samples)[(95 * count + 99) // 100 - 1], 4),
        "operations_per_second": round(count / elapsed, 1),
    }


def fresh_import():
    source = """
import gc
import json
import os
import resource
import subprocess
import time

def live_rss_kib():
    try:
        return int(subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())], text=True))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None

baseline_rss = live_rss_kib()
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
start = time.perf_counter()
import blocklog
import_ms = (time.perf_counter() - start) * 1000
after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
gc.collect()
import_rss = live_rss_kib()
from blocklog import BlocklogClient

client = BlocklogClient(api_key="benchmark")
gc.collect()
idle_rss = live_rss_kib()
client.close()
print(json.dumps([import_ms, after - before, baseline_rss, import_rss, idle_rss]))
"""
    return json.loads(subprocess.check_output([sys.executable, "-c", source], text=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=int, default=10_000)
    args = parser.parse_args()
    imports = [fresh_import() for _ in range(10)]
    results = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "logical_cpu_count": os.cpu_count(),
        "cold_import_median_ms": round(statistics.median(item[0] for item in imports), 2),
        "cold_import_max_ms": round(max(item[0] for item in imports), 2),
        "median_import_rss_delta_mib": round(
            statistics.median(item[1] for item in imports)
            / (1024**2 if sys.platform == "darwin" else 1024),
            2,
        ),
    }
    resident = [sample for sample in imports if None not in sample[2:]]
    if resident:
        results["median_import_resident_delta_mib"] = round(
            statistics.median(sample[3] - sample[2] for sample in resident) / 1024, 2,
        )
        results["median_idle_client_resident_delta_mib"] = round(
            statistics.median(sample[4] - sample[3] for sample in resident) / 1024, 2,
        )
    config = BlocklogConfig(api_key="benchmark", batch_size=1000, event_queue_max_events=1000)
    client = BlocklogClient(config)
    data = {"stage": "test", "count": 3, "labels": ["sample", "benchmark"]}
    event = client._build_event(event_type="custom.benchmark", payload=data)
    results["event_build_and_serialize"] = measure(
        lambda: client._serialize(client._build_event(event_type=event.event_type, payload=data)),
        args.events,
    )
    private, public = generate_keypair()
    message = b"Blocklog local SDK benchmark"
    signed = sign_ed25519(message, private)
    results["ed25519_check"] = measure(lambda: verify_ed25519(message, signed, public), 2000)

    def initialize():
        built = BlocklogClient(config)
        if hasattr(built, "close"):
            built.close()
        else:
            built.transport.client.close()

    results["client_init_and_close"] = measure(initialize, 25)
    if hasattr(client, "close"):
        results["memory_enqueue"] = measure(lambda: client.enqueue(event.event_type, data), 999)
        client.close()
        with TemporaryDirectory() as directory:
            path = str(Path(directory) / "queue.sqlite3")
            with BlocklogClient(config.model_copy(update={"event_queue_path": path})) as durable:
                results["sqlite_enqueue"] = measure(lambda: durable.enqueue(event.event_type, data), 500)
    else:
        results["memory_enqueue"] = measure(lambda: client.enqueue(event.event_type, data), 999)
        client.transport.client.close()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
