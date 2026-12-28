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
