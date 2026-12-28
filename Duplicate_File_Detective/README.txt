DUPLICATE FILE DETECTIVE
Finds files with identical content and compares sequential and parallel processing.

INSTALL AND RUN (Windows, Python 3.9 or newer), from the project folder:
  python -m venv venv
  venv\Scripts\activate
  pip install -r requirements.txt
  streamlit run app.py

HOW IT WORKS
1. Walk the folder and subfolders.  2. Group files by size.
3. SHA-256 only the files that share a size.  4. Equal size and hash = duplicates.
The original is the oldest modification time (then shortest path). This is a rule
of thumb, so check the paths before deleting.

WHERE EACH TOPIC IS (processing.py)
Pool, imap_unordered, close, join : run_pool
Process, start, join              : start_scan (background scan), run_processes (workers)
cpu_count                         : timed_scan (limit), app.py main (default)
os.getpid                         : hash_one, init_worker, run_sequential
Array                             : per-worker file counts and PIDs (run_pool, run_processes)
Value                             : shared "done" counter, cancel flag, Pool slot number
Manager().list()                  : hashed results in run_pool and run_processes
Queue                             : progress from scan process to UI (send_progress, check_scan)
Pipe                              : final report (scan_process -> check_scan)
time.perf_counter                 : timed_scan, start_scan
Data decomposition                : chunksize in run_pool, files[slot::workers] in run_processes

SEQUENTIAL AND PARALLEL
Sequential: one process hashes files one by one. (It still runs in the background
scan process so the page stays responsive, but no worker processes are used.)
Pool: idle workers take the next chunk of files.
Process: each worker gets a fixed share, so uneven file sizes can leave some idle.
CPU cores, configured workers, and workers that processed files are different
numbers: with few files, some workers may get nothing.

SPEEDUP AND EFFICIENCY
Speedup = sequential time / parallel time (above 1 means parallel was faster).
Efficiency = speedup / configured workers (100% would be ideal).
Compare All runs Sequential, Pool and Process. It first reads the files once to reduce disk-cache bias, then times
size grouping, hashing and result grouping, including worker startup. Folder
discovery and page drawing are excluded. Small datasets are often faster
sequentially, and a slow disk can limit speedup. Repeat runs for your report.
