import json
from collections import Counter
from datetime import datetime, timezone

from .state import append_file, private, replace


class Metrics:
    def __init__(self, root, limit=5 * 1024 * 1024, persist=True):
        self.persist = persist
        self.root = root
        self.limit = limit
        self.total = Counter()
        self.keys = {}
        self.models = {}
        self.servers = {}
        self.log_failures = 0

    def record(self, row):
        row["time"] = datetime.now(timezone.utc).isoformat()
        groups = [self.total]
        for table, field in ((self.keys, "key_id"), (self.models, "model"), (self.servers, "server_id")):
            key = row.get(field)
            if key:
                if len(table) >= 64 and key not in table:
                    key = "other"
                groups.append(table.setdefault(key, Counter()))
        for counts in groups:
            counts["received"] += 1
            counts["accepted"] += int(row.get("accepted", False))
            counts[row["outcome"]] += 1
            for field in ("prompt_tokens", "completion_tokens", "inference_s", "output_tps",
                          "input_tps", "load_ns", "first_content_s", "queue_s", "wall_s"):
                if row.get(field) is not None:
                    counts[field] += row[field]
                    counts[field + "_samples"] += 1
        if not self.persist:
            return
        try:
            self.append((json.dumps(row) + "\n").encode())
        except OSError:
            self.log_failures += 1

    def append(self, line):
        if len(line) > min(4096, self.limit):
            raise OSError
        files = [self.root / f"requests-{n}.jsonl" for n in range(5)]
        if files[0].exists():
            private(files[0])
            if files[0].stat().st_size + len(line) > self.limit:
                for n in range(4, 0, -1):
                    if files[n - 1].exists():
                        private(files[n - 1])
                        if files[n].exists():
                            private(files[n])
                        replace(files[n - 1], files[n])
        with append_file(files[0]) as stream:
            stream.write(line)
