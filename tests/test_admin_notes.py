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


def test_blocks_titles_numbered_steps_and_command_blocks():
    section = "\n".join([
        "**Install the timer (as `city`)**",
        "Why it matters, **really**.",
        "1. On the VM: `sudo -iu city`",
        "2. Run:",
        "   ```",
        "   cd /srv/city/app && ./ops/status.py install-user-units",
        "   systemctl --user list-timers city-wake.timer",
        "   ```",
        "3. Check it.",
        "",
        "- a bullet",
    ])
    got = blocks(section)
    assert [b["type"] for b in got] == ["title", "paragraph", "numbered", "code", "numbered", "list"]
    assert got[0]["parts"] == [{"text": "Install the timer (as "}, {"code": "city"}, {"text": ")"}]
    assert {"strong": "really"} in got[1]["parts"]
    assert got[3]["text"] == ("cd /srv/city/app && ./ops/status.py install-user-units\n"
                              "systemctl --user list-timers city-wake.timer")
    assert got[4]["start"] == 3 and got[2]["start"] == 1


def test_a_bold_only_line_is_a_title():
    assert blocks("**Do this**")[0] == {"type": "title", "parts": [{"text": "Do this"}]}
