from tests.integration import windows_loader_trace as trace


def test_summary_keeps_only_allowlisted_dll_event_fields():
    event = {
        "process": "initdb.exe",
        "path": r"D:\temp\xaciona-native-ci-123\private\runtime\bin\libpq.dll",
        "operation": "CreateFile",
        "result": "NAME NOT FOUND",
        "pid": "7816",
        "command_line": "secret",
        "detail": "secret",
    }
    assert trace.summarize_event(event) == (
        "initdb.exe", "libpq.dll", "private-bin", "NAME NOT FOUND", "CreateFile", 7816
    )
    assert trace.summarize_event(dict(event, process="other.exe")) is None
    assert trace.summarize_event(dict(event, path=r"C:\private\password.txt")) is None
    assert trace.summarize_event(dict(event, result="SHARING VIOLATION")) is None


def test_summary_classifies_private_lib_and_windows_locations():
    private_lib = {
        "process": "postgres.exe",
        "path": r"D:\temp\xaciona-native-ci-123\private\runtime\lib\icuuc77.dll",
        "operation": "Load Image",
        "result": "SUCCESS",
    }
    windows = dict(private_lib, path=r"C:\Windows\System32\bcrypt.dll")
    assert trace.summarize_event(private_lib)[2] == "private-lib"
    assert trace.summarize_event(windows)[2] == "system32"


def test_csv_parser_summarizes_unresolved_dll_but_not_successful_loads():
    csv_text = (
        '"Time of Day","Process Name","PID","Operation","Path","Result","Detail"\r\n'
        '"10:00:00","initdb.exe","7816","CreateFile",'
        '"D:\\temp\\xaciona-native-ci-1\\private\\runtime\\bin\\missing.dll",'
        '"NAME NOT FOUND","ignored"\r\n'
        '"10:00:01","initdb.exe","7816","CreateFile",'
        '"D:\\temp\\xaciona-native-ci-1\\private\\runtime\\lib\\missing.dll",'
        '"PATH NOT FOUND","ignored"\r\n'
        '"10:00:02","postgres.exe","9000","Load Image",'
        '"C:\\Windows\\System32\\bcrypt.dll","SUCCESS","ignored"\r\n'
        '"10:00:03","other.exe","11","CreateFile",'
        '"C:\\temp\\not-a-postgres.dll","NAME NOT FOUND","ignored"\r\n'
    )
    events = list(trace.csv_event_records(csv_text))
    assert len(events) == 4
    # Convert a tiny in-memory CSV through the same aggregation path as the file parser.
    from collections import Counter, defaultdict

    counts = Counter()
    groups = defaultdict(lambda: {"failed": 0, "locations": set(), "loaded": False})
    for event in events:
        item = trace.summarize_event(event)
        if item is None:
            continue
        process, dll, location, result, operation, pid = item
        counts[item] += 1
        group = groups[(process, pid, dll)]
        if operation == "Load Image" and result == "SUCCESS":
            group["loaded"] = True
        if result in {"NAME NOT FOUND", "PATH NOT FOUND", "ACCESS DENIED", "INVALID IMAGE FORMAT", "BAD IMAGE"}:
            group["failed"] += 1
            group["locations"].add(location)
    unresolved = [key for key, value in groups.items() if value["failed"] and not value["loaded"]]
    assert unresolved == [("initdb.exe", 7816, "missing.dll")]
    assert ("postgres.exe", 9000, "bcrypt.dll") in groups
    assert not groups[("postgres.exe", 9000, "bcrypt.dll")]["failed"]


def test_csv_rejects_missing_required_columns():
    try:
        list(trace.csv_event_records('"Process Name","Path"\r\n"initdb.exe","x.dll"\r\n'))
    except trace.TraceError as exc:
        assert "missing required columns" in str(exc)
    else:
        raise AssertionError("expected TraceError")
