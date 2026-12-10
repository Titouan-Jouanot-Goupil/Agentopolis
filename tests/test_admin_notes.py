from city.web.admin_notes import blocks, extract


def test_extract_heading_and_stops_at_next_section():
    assert extract("intro\n## For the admin\nWait here\n## Next\nignored") == "Wait here"
    assert extract("## for the admin\nno") == ""
    assert extract("## For the admin\nlast") == "last"


def test_extract_caps_section_length():
    assert len(extract("## For the admin\n" + "x" * 50_010)) == 50_000


def test_blocks_lists_paragraphs_code_and_only_https_links():
    parsed = blocks("""A paragraph with `code` and https://example.com/page.

- first https://example.com/a;
  continued with `more`
- second

http://example.com javascript:alert(1)""")
    assert parsed[0]["type"] == "paragraph"
    assert {"code": "code"} in parsed[0]["parts"]
    assert {"link": "https://example.com/page"} in parsed[0]["parts"]
    assert parsed[1]["type"] == "list"
    assert {"link": "https://example.com/a"} in parsed[1]["items"][0]
    assert any(p.get("text", "").endswith("continued with ") for p in parsed[1]["items"][0])
    last = parsed[2]["parts"]
    assert not any("link" in p for p in last)
