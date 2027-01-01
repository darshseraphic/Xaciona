from tests.integration import windows_loader_trace as trace


def test_summary_excludes_unrelated_paths_and_sensitive_fields():
    event = {"process": "initdb.exe", "path": r"D:\temp\xaciona-native-ci-123\private\runtime\bin\libpq.dll",
             "operation": "CreateFile", "result": "NAME NOT FOUND",
             "command_line": "secret", "detail": "secret"}
    assert trace.summarize_event(event) == ("initdb.exe", "libpq.dll", "private-bin", "NAME NOT FOUND", "CreateFile", None)
    assert trace.summarize_event(dict(event, process="other.exe")) is None
    assert trace.summarize_event(dict(event, path=r"C:\private\password.txt")) is None
    assert trace.summarize_event(dict(event, result="ACCESS DENIED")) is None


def test_collect_paginates_and_keeps_only_allowlisted_fields(monkeypatch):
    event = {"process": "postgres.exe", "path": r"C:\Windows\System32\example.dll",
             "operation": "CreateFile", "result": "SUCCESS", "pid": 123, "detail": "sensitive"}
    pages = iter([
        {"data": {"events": [event]}, "meta": {"has_more": True, "next_cursor": "next"}},
        {"data": {"events": [event]}, "meta": {"has_more": False}},
    ])
    calls = []

    def invoke(*args):
        calls.append(args)
        return next(pages)

    monkeypatch.setattr(trace, "invoke", invoke)
    assert trace.collect("tool", "recording") == [
        {"process": "postgres.exe", "dll": "example.dll", "location": "system32", "result": "SUCCESS",
         "operation": "CreateFile", "pid": 123, "count": 2}
    ]
    assert calls[1][-2:] == ("--cursor", "next")


def test_summary_identifies_private_runtime_library_directory():
    event = {"process": "postgres.exe", "path": r"D:\temp\xaciona-native-ci-123\private\runtime\lib\icu.dll",
             "operation": "Load Image", "result": "SUCCESS"}
    assert trace.summarize_event(event) == ("postgres.exe", "icu.dll", "private-lib", "SUCCESS", "Load Image", None)
