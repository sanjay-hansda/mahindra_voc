"""Offline tests for voc/collectors/teambhp_import.py on a synthetic saved page.

Run: .venv\\Scripts\\python tests\\test_teambhp_import.py
"""
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voc.collectors import teambhp_import as ti  # noqa: E402

THREAD = "https://www.team-bhp.com/forum/official-new-car-reviews/301234-mahindra-xuv-7xo-review"
ICON = "![Old](https://www.team-bhp.com/forum/images/bhpsilverrounded/statusicon/post_old.gif \"Old\")"
ONLINE = "![{u} is offline](https://www.team-bhp.com/forum/images/bhpsilverrounded/statusicon/user_offline.gif \"{u} is offline\")"


def member(u):
    return f"[{u}](https://www.team-bhp.com/forum/members/{u.lower()}.html)"


def page(n: int, posts: str) -> str:
    url = f"{THREAD}.html" if n == 1 else f"{THREAD}-{n}.html"
    return (f"# Source: {url}\n\n| Page {n}  <br>of 2 | [Next >]({THREAD}-2.html) |\n\n{posts}\n"
            "Copyright ©2000 - 2026, Team-BHP.com\n")


def table_post(n, pid, u, date, body, page_url):
    return (f"|     |\n| --- |\n| {ICON} {date}  <br><br>#[**{n}**]({page_url}#post{pid} \"permalink\") |\n"
            f"| {member(u)}<br><br>BHPian<br><br>Location: Pune<br><br>Posts: 120<br><br>Thanked: 45 Times |\n"
            f"| {body} |\n|     |\n| {ONLINE.format(u=u)}<br><br>(3) Thanks |\n\n")


P1 = page(1, table_post(1, "7000001", "Owner1", "9th October 2026, 11:32",
                        "Took delivery of my XUV 7XO AX7 last week.  <br>  <br>The ride is plush but the infotainment lags.",
                        f"{THREAD}.html")
          + table_post(2, "7000002", "Reader2", "9th October 2026, 12:05",
                       "View My Garage  <br>  <br>re: Mahindra XUV 7XO Review  <br>  <br>* * *  <br>  <br>Congrats! How is the mileage in city?",
                       f"{THREAD}.html"))

P2 = page(2, f"""{ICON} 10th October 2026, 08:15

#[**16**]({THREAD}-2.html#post7000016 "permalink")

{member("Owner1")}

BHPian

Location: Pune

Posts: 121

Thanked: Once

Infractions: 0/1 (5)

Quote:

Originally Posted by **Reader2** [![View Post](https://x/viewpost.png "View Post")]({THREAD}.html#post7000002)

Congrats! How is the mileage in city?

About 9 km/l in Pune traffic, 14 on the highway.

Quote:

Originally Posted by **SomeoneElse** [![View Post](https://x/viewpost.png "View Post")]({THREAD}.html#post6999999)

Is the third row usable?

Only for kids on short trips.

_Last edited by Owner1 : 10th October 2026 at 08:20._

{ONLINE.format(u="Owner1")}

(2) Thanks
""") + table_post(17, "7000017", "OffTopic", "10th October 2026, 09:00",
                  "Unrelated: my Swift needs new tyres, any suggestions?", f"{THREAD}-2.html")

OTHER = "https://www.team-bhp.com/forum/electric-cars/302000-tata-punch-ev-review"


def quote_post(n, pid, u, date, q_author, q_pid, q_text, own):
    return (f"{ICON} {date}\n\n#[**{n}**]({OTHER}.html#post{pid} \"permalink\")\n\n{member(u)}\n\nBHPian\n\n"
            f"Posts: 10\n\nThanked: 2 Times\n\nQuote:\n\nOriginally Posted by **{q_author}** "
            f"[![View Post](https://x/viewpost.png \"View Post\")]({OTHER}.html#post{q_pid})\n\n{q_text}\n\n{own}\n\n"
            f"{ONLINE.format(u=u)}\n\n(1) Thanks\n\n")


# a thread about another brand: only the Thar post, and the reply that answers it, are about Mahindra
P3 = (f"# Source: {OTHER}.html\n\n| Page 1  <br>of 1 |\n\n"
      + table_post(1, "7100001", "PunchOwner", "1st November 2026, 10:00",
                   "My Punch EV does 250 km on a charge.", f"{OTHER}.html")
      + table_post(2, "7100002", "Cross", "1st November 2026, 11:00",
                   "Coming from a Thar, the Punch feels light.", f"{OTHER}.html")
      + quote_post(3, "7100003", "Asker", "1st November 2026, 12:00", "Cross", "7100002",
                   "Coming from a Thar, the Punch feels light.", "How bad was the ride on bad roads?")
      + quote_post(4, "7100004", "Asker2", "1st November 2026, 13:00", "PunchOwner", "7100001",
                   "My Punch EV does 250 km on a charge.", "Is that with the AC on?")
      + "Copyright ©2000 - 2026, Team-BHP.com\n")


def _load():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "p1.md").write_text(P1, encoding="utf-8")
        Path(d, "p2.md").write_text(P2, encoding="utf-8")
        return ti.load([Path(d)])


def test_parse_page_basics():
    p = ti.parse_page(P2, datetime(2026, 10, 11, tzinfo=timezone.utc))
    assert p["thread_id"] == "301234" and p["page"] == 2
    assert p["url"] == f"{THREAD}.html", p["url"]           # page 2 maps back to the thread's page-1 URL
    assert p["section"] == "official-new-car-reviews"
    assert [x["position"] for x in p["posts"]] == [16, 17]
    assert p["posts"][0]["author"] == "Owner1"
    assert p["posts"][0]["published_at"] == "2026-10-10T02:45:00+00:00"   # 08:15 IST


def test_quotes_titles_and_items():
    posts, stats = _load()
    assert stats == {"files": 2, "unparsed": 0, "posts": 4, "threads": 1}, stats
    by = {p["position"]: p for p in posts}
    assert by[1]["text"].startswith("Took delivery") and "infotainment lags" in by[1]["text"]
    assert by[2]["text"] == "Congrats! How is the mileage in city?"   # "Re:" title and * * * removed
    own = by[16]["text"]
    assert "About 9 km/l" in own and "Only for kids" in own
    assert "Congrats" not in own and "third row usable" not in own and "Last edited" not in own, own
    assert [sid for sid, _ in by[16]["quoted"]] == ["7000002", "6999999"]
    assert by[16]["quoted"][0][1] == "Congrats! How is the mileage in city?"
    assert by[1]["thread"]["title"] == "Mahindra XUV 7XO Review"   # real title taken from the "Re:" line

    items, skipped = ti.to_items(posts)
    assert skipped["not_mahindra"] == 0   # every post sits in a thread whose title names the XUV 7XO
    first = next(i for i in items if i["kind"] == "thread")
    assert first["native_id"] == "301234" and first["url"] == f"{THREAD}.html"
    reply = next(i for i in items if i["native_id"] == "301234-7000016")
    assert reply["kind"] == "reply" and reply["url"] == f"{THREAD}-2.html#post7000016"
    assert reply["voice"] == "public" and reply["title"] == "Mahindra XUV 7XO Review"
    assert first["likes"] == 3 and reply["likes"] == 2   # "(3) Thanks" / "(2) Thanks"

    items, skipped = ti.to_items(posts, since="2026-10-10T00:00:00+00:00")
    assert skipped["older"] == 2 and len(items) == 2


def test_reply_kept_through_its_quote():
    with tempfile.TemporaryDirectory() as d:
        Path(d, "p3.md").write_text(P3, encoding="utf-8")
        posts, _ = ti.load([Path(d)])
    items, skipped = ti.to_items(posts)
    ids = {i["native_id"]: i for i in items}
    assert set(ids) == {"302000-7100002", "302000-7100003"}, set(ids)
    assert ids["302000-7100002"]["context"] == "Electric Cars"            # names the Thar itself
    reply = ids["302000-7100003"]                                          # quotes the Thar post
    assert reply["text"] == "How bad was the ride on bad roads?"
    assert reply["context"] == "Quoted post: Coming from a Thar, the Punch feels light."
    assert skipped["via_quote"] == 1 and skipped["not_mahindra"] == 2, skipped


def test_profile_lines_in_first_paragraph():
    strip = lambda t: ti._INFO_PREFIX.sub("", t, count=1)
    assert strip("Infractions: 0/1 (5) Lovely review!") == "Lovely review!"
    assert strip("Thanked: 1,705 Times |\\ Windsor has more legroom.") == "Windsor has more legroom."
    assert strip("BHPians love to travel.") == "BHPians love to travel."


def test_excerpt_starts_where_mahindra_is_named():
    chatter = "Thank you all for the kind words and encouragement. " * 15   # > 600 characters
    post = chatter + "\n\nThanks a lot! Having owned the 3-door Thar earlier, the ROXX is in a different league."
    assert ti._excerpt(post).startswith("…Having owned the 3-door Thar earlier"), ti._excerpt(post)[:60]
    assert ti._excerpt("Short post about the XUV700.") == "Short post about the XUV700."
    plain = "No model is named here. " * 40
    assert ti._excerpt(plain).startswith("No model is named here.")   # nothing to jump to: keep the opening
    assert ti._excerpt(plain).endswith("…") and len(ti._excerpt(plain)) <= ti.EXCERPT + 1


def test_moderator_notes_dropped():
    lines = ["**Moderator Note: Do not use AI.", "", "We take pride. **Do not rewrite**.", "", "Visit the rules.**",
             "", "Hi everyone,", "My XUV700 broke."]
    assert ti._drop_mod_notes(lines) == ["", "Hi everyone,", "My XUV700 broke."]
    assert ti._drop_mod_notes(["Mine.", "**Moderator Note: Proof-read.**", "Also mine."]) == ["Mine.", "Also mine."]
    assert ti._drop_mod_notes(["**Moderator Note: never closed", "Own words."]) == ["Own words."]


def test_refresh_reads_folders_when_files_change():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE http_cache (url TEXT PRIMARY KEY, etag TEXT, last_modified TEXT, checked_at TEXT)")
    first_post_only = page(1, table_post(1, "7000001", "Owner1", "9th October 2026, 11:32",
                                         "Took delivery of my XUV 7XO AX7 last week.", f"{THREAD}.html"))
    configured = ti.folders
    with tempfile.TemporaryDirectory() as d:
        ti.folders = lambda: [Path(d), Path(d, "not-there")]
        try:
            Path(d, "2026-12").mkdir()
            Path(d, "2027-01").mkdir()
            Path(d, "2026-12", "p1.md").write_text(first_post_only, encoding="utf-8")  # same page, saved earlier
            Path(d, "2027-01", "p1.md").write_text(P1, encoding="utf-8")
            Path(d, "2027-01", "p2.md").write_text(P2, encoding="utf-8")
            items = ti.collect(7, conn)
            posts, _ = ti.load([Path(d, "2027-01")])
            assert [i["native_id"] for i in items] == [i["native_id"] for i in ti.to_items(posts)[0]]
            assert ti.collect(7, conn) == []                      # nothing added or changed: not read again
            Path(d, "2027-01", "p3.md").write_text(P3, encoding="utf-8")
            assert {i["native_id"] for i in ti.collect(7, conn)} >= {"302000-7100002"}
        finally:
            ti.folders = configured


def test_title_from_slug():
    assert ti.title_from_slug("mahindra-xuv-7xo-review") == "Mahindra XUV 7XO review"
    assert ti.title_from_slug("amt-long-term-ownership-experiences") == "AMT long term ownership experiences"


if __name__ == "__main__":
    tests = [v for k, v in dict(globals()).items() if k.startswith("test_")]
    for t in tests:
        t()
        print("ok  ", t.__name__)
    print(f"{len(tests)} passed")
