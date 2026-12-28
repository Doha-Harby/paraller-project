"""Streamlit interface. Run with: streamlit run app.py"""
import multiprocessing as mp
import os
import tempfile
import time

import pandas as pd
import streamlit as st

import processing as pr


def size_text(size):
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def save_uploaded_files(uploaded_files):
    """Save files selected in the browser to a temporary folder on the server."""
    folder = tempfile.mkdtemp(prefix="duplicate_detective_")

    for uploaded_file in uploaded_files:
        # Streamlit directory uploads include relative paths in UploadedFile.name.
        relative_path = uploaded_file.name.replace("\\", "/")
        parts = relative_path.split("/")

        # Reject absolute paths and path traversal attempts.
        if relative_path.startswith("/") or any(part == ".." for part in parts):
            raise ValueError(f"Invalid uploaded file path: {uploaded_file.name}")

        parts = [part for part in parts if part not in ("", ".")]
        if not parts:
            continue

        destination = os.path.join(folder, *parts)
        os.makedirs(os.path.dirname(destination), exist_ok=True)

        with open(destination, "wb") as output_file:
            output_file.write(uploaded_file.getbuffer())

    return folder


@st.fragment(run_every=0.5)  # only this part refreshes, so the UI stays responsive
def live_progress():
    job = st.session_state.get("job")
    if not job:
        return
    report = pr.check_scan(job)
    if report:
        st.session_state.job = None
        st.session_state.report = report
        st.rerun()
    last = job["last"]
    share = min(last["done"] / last["total"], 1.0) if last["total"] else 0.0
    st.progress(share, text=f"{last['status']}: {share:.0%}")
    a, b, c, d = st.columns(4)
    a.metric("Files processed", f"{last['done']} / {last['total']}")
    b.metric("Elapsed", f"{time.perf_counter() - job['start']:.1f} s")
    c.metric("Method", job["mode"])
    d.metric("Configured workers", job["workers"])
    if last["pids"]:
        st.caption("Worker PIDs (files done): " +
                   ", ".join(f"{p} ({n})" for p, n in last["pids"].items()))
    if st.button("Cancel scan"):
        job["stop"].value = 1


def delete_box(report, copies, key):
    """Choose extra copies, confirm, delete. Used in each group and in Manage files."""
    selected = st.multiselect("Extra copies to delete", list(copies), key=key)
    if not selected:
        return
    st.write(f"Space to recover: **{size_text(sum(copies[p] for p in selected))}**")
    st.code("\n".join(selected), language=None)
    sure = st.checkbox("I confirm permanent deletion of the files listed above",
                       key=key + str(selected))
    if st.button("Delete selected copies", disabled=not sure, key=key + "button"):
        groups = report["groups"]
        deleted, failed, freed = pr.delete_copies(groups, set(selected))
        remaining = []
        for g in groups:
            kept = [r for r in g if r["path"] not in deleted]
            if len(kept) > 1:
                remaining.append(kept)
        report["groups"] = remaining
        report["discovered"] -= len(deleted)
        st.session_state.message = (f"Deleted {len(deleted)} files and freed "
                                    f"{size_text(freed)}.  \n" + "  \n".join(failed))
        st.rerun()


def set_pending(path):
    st.session_state.pending = path


def confirm_delete(report, group, path):
    ok, text = pr.delete_one(group, path)
    if ok:
        group[:] = [r for r in group if r["path"] != path]  # next file becomes the original
        report["groups"] = [g for g in report["groups"] if len(g) > 1]
        report["discovered"] -= 1
    st.session_state.message = text
    st.session_state.pending = None


def file_rows(report, group):
    """One line with a Delete button for every file in the group."""
    for i, item in enumerate(group):
        path = item["path"]
        info, button = st.columns([6, 1])
        info.write("**Original**" if i == 0 else "Extra copy")
        info.code(path, language=None)
        button.button("Delete", key="del" + path, on_click=set_pending, args=(path,))
        if st.session_state.get("pending") == path:
            st.warning("Delete this file permanently? It will not go to the Recycle Bin.")
            yes, no = st.columns(2)
            yes.button("Yes, delete", key="yes" + path, type="primary",
                       on_click=confirm_delete, args=(report, group, path))
            no.button("Cancel", key="no" + path, on_click=set_pending, args=(None,))


def show_results(report):
    stats = pr.statistics(report)
    groups = report["groups"]
    if "message" in st.session_state:
        st.success(st.session_state.pop("message"))
    if report["cancelled"]:
        st.warning("Scan cancelled. These results are partial.")
    if report["errors"]:
        st.warning(f"{len(report['errors'])} files could not be read and were skipped.")
    cards = [("Files discovered", report["discovered"]), ("Candidates hashed", report["processed"]),
             ("Unique files", "—" if report["cancelled"] else stats["unique"]),
             ("Duplicate groups", len(groups)), ("Files in groups", stats["in_groups"]),
             ("Extra copies", stats["extra"]), ("Size of extra copies", size_text(stats["recoverable"])),
             ("Recoverable space", size_text(stats["recoverable"])),
             ("Workers used", len(report["pid_counts"])), ("Pool time" if report.get("comparison") else "Execution time", f"{report['time']:.3f} s")]
    for start in (0, 5):
        for column, (label, value) in zip(st.columns(5), cards[start:start + 5]):
            column.metric(label, value)

    results_tab, compare_tab, manage_tab = st.tabs(["Duplicates", "Performance", "Manage files"])
    rows = [{"Group": n, "Role": "Original" if i == 0 else "Extra copy",
             "Name": os.path.basename(r["path"]), "Path": r["path"], "Size (bytes)": r["size"],
             "SHA-256": r["hash"], "Worker PID": r["pid"]}
            for n, g in enumerate(groups, 1) for i, r in enumerate(g)]

    with results_tab:
        st.caption(f"Method: {report['method']}. Configured workers: {report['workers']}. "
                   f"Files per PID: {report['pid_counts']}")
        if not rows:
            st.info("No duplicate files found.")
        else:
            table = pd.DataFrame(rows)
            search = st.text_input("Search by name or path")
            if search:
                table = table[table["Path"].str.contains(search, case=False, regex=False)]
            st.dataframe(table, hide_index=True)
            st.download_button("Download CSV report", pd.DataFrame(rows).to_csv(index=False)
                               .encode("utf-8-sig"), "duplicates.csv", "text/csv")
            if len(groups) > 50:
                st.caption("Showing the first 50 groups. The table and CSV contain all of them.")
            for n, group in enumerate(groups[:50], 1):
                with st.expander(f"Duplicate group {n}: {len(group)} files, "
                                 f"{size_text(group[0]['size'])} each",
                                 expanded=any(r["path"] == st.session_state.get("pending") for r in group)):
                    st.dataframe(pd.DataFrame([r for r in rows if r["Group"] == n]), hide_index=True)
                    file_rows(report, group)

    with compare_tab:
        data = report.get("comparison")
        if not data:
            st.info("Choose Compare All and start a scan to compare the methods.")
        elif report["cancelled"]:
            st.info("The comparison was cancelled, so no speedup is shown.")
        else:
            names = ["Sequential", "Parallel Pool", "Parallel Process"]
            runs = [data["seq"], data["par"], data["proc"]]
            seq_time = data["seq"]["time"]
            for column, name, run in zip(st.columns(3), names, runs):
                column.metric(f"{name} time", f"{run['time']:.3f} s")
                if name != "Sequential":
                    speedup = seq_time / run["time"]
                    column.metric("Speedup", f"{speedup:.2f}x")
                    column.metric("Efficiency", f"{speedup / run['workers']:.0%}")
                column.write(f"Configured workers: {run['workers']}  \nWorkers that processed files: "
                             f"{len(run['pid_counts'])}  \nFiles processed: {run['processed']}  \n"
                             f"Duplicate groups: {len(run['groups'])}")
            times = [run["time"] for run in runs]
            st.bar_chart(pd.DataFrame({"Seconds": times}, index=names))
            fastest = names[times.index(min(times))]
            st.success(f"Fastest method on this dataset: {fastest}.")
            if fastest == "Sequential":
                st.warning("Parallel processing was not faster here. Process startup and "
                           "communication cost more than the time saved.")
            if data["same"]:
                st.success("All three methods produced identical duplicate groups.")
            else:
                st.error("The results differ. Files may have changed during the scan.")

    with manage_tab:
        copies = {r["path"]: r["size"] for g in groups for r in g[1:]}
        if not copies:
            st.info("There are no extra copies to delete.")
            return
        st.write("The original in each group (oldest modification time) is always kept.")
        delete_box(report, copies, "manage")


def main():
    st.set_page_config(page_title="Duplicate File Detective", page_icon="🔍", layout="wide")
    st.markdown("<style>[data-testid='stMetric']{border-left:3px solid #4a7fd4;"
                "background:#f3f7fd;padding:8px 12px}</style>", unsafe_allow_html=True)
    st.title("Duplicate File Detective")
    st.write("Find identical files and compare sequential with parallel processing.")

    st.session_state.setdefault("folder", "")
    busy = bool(st.session_state.get("job"))
    cores = mp.cpu_count()

    st.subheader("Select a folder to scan")
    folder = st.text_input(
        "Local folder path (for running the app on your computer)",
        key="folder",
        disabled=busy,
        help="This path is used only when running the app locally. On Streamlit Cloud, use the folder uploader below.",
    )
    uploaded_files = st.file_uploader(
        "Browse and select a folder from your computer",
        accept_multiple_files="directory",
        disabled=busy,
        key="folder_uploader",
        help="Choose a folder. Its files and subfolders will be uploaded for scanning.",
    )
    if uploaded_files:
        st.success(f"{len(uploaded_files)} file(s) selected and ready to scan.")

    a, b, c = st.columns(3)
    mode = a.selectbox("Processing method", pr.MODES, disabled=busy)
    if mode == "Sequential":
        workers = 1
        b.metric("Number of workers", 1)
    else:
        workers = b.number_input("Number of workers", 1, min(cores, 61),
                                 min(max(1, cores - 1), 61), disabled=busy)
    c.metric("Available CPU cores", cores)

    if st.button("Start scan", type="primary", disabled=busy):
        try:
            if uploaded_files:
                scan_folder = save_uploaded_files(uploaded_files)
            elif folder and os.path.isdir(folder):
                scan_folder = folder
            else:
                st.error("Please select a folder using Browse, or enter a valid local folder path.")
                st.stop()

            st.session_state.report = None
            st.session_state.job = pr.start_scan(scan_folder, mode, int(workers))
            st.rerun()
        except Exception as exc:
            st.error(f"Could not prepare the folder for scanning: {exc}")

    live_progress()
    report = st.session_state.get("report")
    if report:
        if "failed" in report:
            st.error(f"Scan failed: {report['failed']}")
        else:
            show_results(report)


if __name__ == "__main__":
    mp.freeze_support()
    main()