import json
from datetime import date

from city.planner.usage import aggregate_lines, update


def test_aggregate_lines_counts_only_recent_assistant_usage():
    lines = [
        '{"type":"assistant","timestamp":"2026-12-11T00:30:00Z","message":{"usage":{"input_tokens":10,"output_tokens":4,"cache_read_input_tokens":3,"cache_creation_input_tokens":2},"content":[{"text":"private transcript"}]}}',
        '{"type":"assistant","timestamp":"2026-12-10T23:30:00-02:00","message":{"usage":{"input_tokens":7,"output_tokens":1}}}',
        '{"type":"user","timestamp":"2026-12-11T01:00:00Z","message":{"usage":{"input_tokens":900}}}',
        '{"type":"assistant","timestamp":"2026-12-11T02:00:00Z","message":{"content":[]}}',
        '{"type":"assistant","timestamp":"2026-11-11T12:00:00Z","message":{"usage":{"input_tokens":500}}}',
        'not json',
        '{"type":"assistant","timestamp":"bad","message":{"usage":{"input_tokens":3}}}',
        '{"type":"assistant","timestamp":"2026-12-11T03:00:00Z","message":{"usage":{"input_tokens":true,"output_tokens":-3}}}',
    ]
    assert aggregate_lines(lines, date(2026, 12, 11)) == {
        "2026-12-11": {"input": 17, "output": 5, "cache_read": 3, "cache_write": 2},
    }


def test_repeated_content_blocks_count_message_once():
    line = '{"type":"assistant","timestamp":"2026-12-11T00:30:00Z","requestId":"req-1","message":{"id":"msg-1","usage":{"input_tokens":10,"output_tokens":4}}}'
    assert aggregate_lines([line, line, line], date(2026, 12, 11)) == {
        "2026-12-11": {"input": 10, "output": 4, "cache_read": 0, "cache_write": 0},
    }


def test_update_writes_aggregate_without_transcript_text(tmp_path):
    project = tmp_path / "projects" / "encoded-project" / "subagents"
    project.mkdir(parents=True)
    (project / "session.jsonl").write_text(
        '{"type":"assistant","timestamp":"2026-12-11T00:00:00Z","message":{"usage":{"input_tokens":12},"content":[{"text":"secret words"}]}}\n'
    )
    output = tmp_path / "run" / "usage.json"
    update([tmp_path / "projects"], output, date(2026, 12, 11))
    text = output.read_text()
    assert "secret words" not in text
    assert json.loads(text) == {
        "2026-12-11": {"input": 12, "output": 0, "cache_read": 0, "cache_write": 0}
    }


def test_the_automatic_runs_count_too_and_nothing_counts_twice(tmp_path):
    line = '{"type":"assistant","timestamp":"2026-12-11T00:30:00Z","%s":"r1","message":{"id":"%s","usage":{"input_tokens":10}}}\n'
    for folder, text in (("projects", line % ("requestId", "a")), ("reviews", line % ("request_id", "a") + line % ("request_id", "b"))):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "1.jsonl").write_text(text)
    update([tmp_path / "projects", tmp_path / "missing", tmp_path / "reviews"], tmp_path / "usage.json", date(2026, 12, 11))
    assert json.loads((tmp_path / "usage.json").read_text())["2026-12-11"]["input"] == 20
