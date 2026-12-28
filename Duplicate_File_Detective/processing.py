"""Duplicate detection and multiprocessing logic (no Streamlit code here)."""
import hashlib
import multiprocessing as mp
import os
import queue
import time

MODES = ["Sequential", "Parallel Pool", "Parallel Process", "Compare All"]

# Shared objects used inside Pool workers (set once by init_worker)
shared_done = shared_counts = shared_stop = None
my_slot = 0


def discover_files(folder, stop):
    """Collect path, size and modification time of every file."""
    files = []
    for root, _, names in os.walk(folder):
        if stop.value:
            break
        for name in names:
            path = os.path.join(root, name)
            try:
                if not os.path.islink(path):
                    info = os.stat(path)
                    files.append({"path": path, "size": info.st_size, "mtime": info.st_mtime})
            except OSError:
                pass  # unreadable or removed file
    return files


def find_candidates(files):
    """Only files that share their size with another file can be duplicates."""
    by_size = {}
    for f in files:
        by_size.setdefault(f["size"], []).append(f)
    return [f for group in by_size.values() if len(group) > 1 for f in group]


def calculate_hash(path):
    """SHA-256 of a file, read in 1 MB blocks. None if it cannot be read."""
    sha = hashlib.sha256()
    try:
        with open(path, "rb") as file:
            while block := file.read(1024 * 1024):
                sha.update(block)
    except OSError:
        return None
    return sha.hexdigest()


def hash_one(file):
    result = dict(file)
    result["hash"] = calculate_hash(file["path"])
    result["pid"] = os.getpid()
    return result


def group_duplicates(results):
    by_key = {}
    for r in results:
        if r["hash"]:
            by_key.setdefault((r["size"], r["hash"]), []).append(r)
    groups = []
    for key in sorted(by_key):
        if len(by_key[key]) > 1:
            # The first item (oldest, then shortest path) is the "original"
            groups.append(sorted(by_key[key], key=lambda r: (r["mtime"], len(r["path"]), r["path"])))
    return groups


def send_progress(q, status, done, total, pids):
    q.put({"status": status, "done": done, "total": total, "pids": pids})


# ---------- Sequential ----------
def run_sequential(files, q, stop):
    results = []
    for number, f in enumerate(files, 1):
        if stop.value:
            break
        results.append(hash_one(f))
        send_progress(q, "Hashing (Sequential)", number, len(files), {os.getpid(): number})
    return results, {os.getpid(): len(results)}


# ---------- Pool ----------
def init_worker(done, counts, pids, next_slot, stop):
    """Runs once in each Pool worker: keep the shared memory and take a slot."""
    global shared_done, shared_counts, shared_stop, my_slot
    shared_done, shared_counts, shared_stop = done, counts, stop
    with next_slot.get_lock():
        my_slot = next_slot.value
        next_slot.value += 1
    pids[my_slot] = os.getpid()


def pool_task(file):
    if shared_stop.value:
        return None
    result = hash_one(file)
    with shared_done.get_lock():
        shared_done.value += 1
    shared_counts[my_slot] += 1  # each worker writes only its own slot
    return result


def used_workers(pids, counts):
    return {pid: count for pid, count in zip(pids, counts) if count > 0}


def run_pool(files, workers, q, stop):
    done = mp.Value("i", 0)
    next_slot = mp.Value("i", 0)
    counts = mp.Array("i", workers)
    pids = mp.Array("i", workers)
    with mp.Manager() as manager:
        results = manager.list()
        pool = mp.Pool(workers, initializer=init_worker,
                       initargs=(done, counts, pids, next_slot, stop))
        chunk = max(1, len(files) // (workers * 8))  # data decomposition
        for result in pool.imap_unordered(pool_task, files, chunksize=chunk):
            if result:
                results.append(result)
            send_progress(q, "Hashing (Pool)", done.value, len(files), used_workers(pids, counts))
        pool.close()
        pool.join()
        return list(results), used_workers(pids, counts)


# ---------- Process ----------
def process_worker(chunk, slot, done, counts, results, stop):
    for f in chunk:
        if stop.value:
            break
        results.append(hash_one(f))
        with done.get_lock():
            done.value += 1
        counts[slot] += 1


def run_processes(files, workers, q, stop):
    done = mp.Value("i", 0)
    counts = mp.Array("i", workers)
    with mp.Manager() as manager:
        results = manager.list()
        processes = []
        for slot in range(workers):
            chunk = files[slot::workers]  # every worker takes each N-th file
            p = mp.Process(target=process_worker,
                           args=(chunk, slot, done, counts, results, stop))
            p.start()
            processes.append(p)
        pids = [p.pid for p in processes]
        while any(p.is_alive() for p in processes):
            send_progress(q, "Hashing (Process)", done.value, len(files), used_workers(pids, counts))
            time.sleep(0.1)
        for p in processes:
            p.join()
        if not stop.value and any(p.exitcode != 0 for p in processes):
            raise RuntimeError("A worker process stopped unexpectedly.")
        send_progress(q, "Grouping results", done.value, len(files), used_workers(pids, counts))
        return list(results), used_workers(pids, counts)


def timed_scan(mode, files, workers, q, stop):
    """Time hashing + grouping only (discovery and GUI are excluded)."""
    start = time.perf_counter()
    candidates = find_candidates(files)
    count = max(1, min(workers, mp.cpu_count(), len(candidates), 61))  # 61 = Windows Pool limit
    if mode == "Sequential" or not candidates:
        count = 1
        results, pid_counts = run_sequential(candidates, q, stop)
    elif mode == "Parallel Pool":
        results, pid_counts = run_pool(candidates, count, q, stop)
    else:
        results, pid_counts = run_processes(candidates, count, q, stop)
    groups = group_duplicates(results)
    return {"method": mode, "time": time.perf_counter() - start, "groups": groups,
            "discovered": len(files), "candidates": len(candidates),
            "processed": len(results), "workers": count, "pid_counts": pid_counts,
            "errors": [r["path"] for r in results if not r["hash"]]}


def signature(groups):
    """Comparable form of the groups (ignores PIDs)."""
    return [[r["path"] for r in group] for group in groups]


def scan_process(folder, mode, workers, q, conn, stop):
    """Background Process: scans, reports progress by Queue, result by Pipe."""
    try:
        q.put({"status": "Discovering files", "done": 0, "total": 0, "pids": {}})
        files = discover_files(folder, stop)
        if mode == "Compare All":
            # Read everything once first, so the second method gets no disk-cache advantage
            candidates = find_candidates(files)
            for number, f in enumerate(candidates, 1):
                if stop.value:
                    break
                calculate_hash(f["path"])
                send_progress(q, "Warming up file cache", number, len(candidates), {})
            seq = timed_scan("Sequential", files, 1, q, stop)
            par = timed_scan("Parallel Pool", files, workers, q, stop)
            proc = timed_scan("Parallel Process", files, workers, q, stop)
            report = dict(par)
            report["comparison"] = {
                "seq": seq, "par": par, "proc": proc,
                "same": signature(seq["groups"]) == signature(par["groups"])
                        == signature(proc["groups"])}
        else:
            report = timed_scan(mode, files, workers, q, stop)
        report["cancelled"] = bool(stop.value)
        conn.send(report)
    except Exception as error:
        conn.send({"failed": str(error)})
    finally:
        conn.close()


def start_scan(folder, mode, workers):
    q = mp.Queue()
    parent_conn, child_conn = mp.Pipe(duplex=False)
    stop = mp.Value("i", 0)
    process = mp.Process(target=scan_process,
                         args=(folder, mode, workers, q, child_conn, stop))
    process.start()
    child_conn.close()
    return {"process": process, "queue": q, "conn": parent_conn, "stop": stop,
            "start": time.perf_counter(), "mode": mode, "workers": workers,
            "last": {"status": "Starting", "done": 0, "total": 0, "pids": {}}}


def check_scan(job):
    """Return the final report, or None while the scan is still running."""
    try:
        while True:
            job["last"] = job["queue"].get_nowait()
    except queue.Empty:
        pass
    alive = job["process"].is_alive()
    if job["conn"].poll():  # receive BEFORE join to avoid a blocked pipe
        try:
            report = job["conn"].recv()
        except EOFError:
            report = {"failed": "The scan process ended without a report."}
    elif not alive:
        report = {"failed": "The scan process ended without a report."}
    else:
        return None
    # Keep emptying the queue so the child can finish
    while job["process"].is_alive():
        try:
            job["queue"].get(timeout=0.1)
        except queue.Empty:
            pass
    job["process"].join()
    return report


def statistics(report):
    groups = report["groups"]
    in_groups = sum(len(g) for g in groups)
    extra = in_groups - len(groups)
    return {"in_groups": in_groups, "extra": extra,
            "unique": report["discovered"] - extra - len(report["errors"]),
            "recoverable": sum(g[0]["size"] * (len(g) - 1) for g in groups)}


def delete_copies(groups, selected):
    """Delete chosen copies. The original (index 0) is never deleted."""
    deleted, failed, freed = [], [], 0
    for group in groups:
        original = group[0]
        for item in group[1:]:
            path = item["path"]
            if path not in selected:
                continue
            # Re-check both files: they may have changed since the scan
            if (os.path.samefile(original["path"], path) if os.path.exists(path)
                    and os.path.exists(original["path"]) else True):
                failed.append(f"{path}: missing, or the same file as the original")
            elif not (calculate_hash(original["path"]) == calculate_hash(path) == item["hash"]):
                failed.append(f"{path}: content changed or unreadable, please scan again")
            else:
                try:
                    os.remove(path)
                    deleted.append(path)
                    freed += item["size"]
                except OSError as error:
                    failed.append(f"{path}: {error}")
    return deleted, failed, freed


def delete_one(group, path):
    """Delete any file of a group, only if another identical file stays."""
    target = next(r for r in group if r["path"] == path)
    if not os.path.exists(path):
        return False, "The file is already missing."
    if calculate_hash(path) != target["hash"]:
        return False, "The file changed after the scan. Please scan again."
    for other in group:
        if (other["path"] != path and os.path.exists(other["path"])
                and not os.path.samefile(other["path"], path)
                and calculate_hash(other["path"]) == target["hash"]):
            try:
                os.remove(path)
            except OSError as error:
                return False, str(error)
            return True, f"Deleted: {path}"
    return False, "Not deleted: no other identical copy was found."
