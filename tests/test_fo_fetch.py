"""`shunkan fetch fo`: a fake nsearchives client, small zips, no network."""

import io
import zipfile
from datetime import date, timedelta

import httpx
import pytest
from test_fo_iv import day_rows, write_day

import shunkan
from shunkan.data import fo_bhav, fo_fetch, fo_iv

SAT = date(2024, 8, 3)
DAYS = [date(2024, 8, 1), date(2024, 8, 2), SAT]
TODAY = date(2024, 8, 5)
DENIED = b"<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY>You don't have permission"


@pytest.fixture(scope="module")
def bodies(tmp_path_factory):
    src = tmp_path_factory.mktemp("nse")
    return {fo_bhav.url_for(d): write_day(src, d, day_rows(d)).read_bytes() for d in DAYS}


def fake(bodies, seen, special=None):
    special = special or {}

    def handler(request):
        url = str(request.url)
        seen.append((fo_bhav._day_of(url.rsplit("/", 1)[-1]), request.headers["user-agent"]))
        if url in special:
            got = special[url]
            if isinstance(got, list):
                got = got.pop(0)
            if isinstance(got, Exception):
                raise got
            return got
        if url in bodies:
            return httpx.Response(200, content=bodies[url])
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def run(root, client, need=None, days=None, lines=None, today=TODAY, **kw):
    days = days if days is not None else fo_fetch.recent_days(today)
    out = lines.append if lines is not None else (lambda *a: None)
    return fo_fetch.fetch(days, need=need, root=root, client=client, today=today, pause=0,
                          out=out, **kw)


def seen_days(seen):
    return [d for d, _ in seen]


def test_honest_user_agent_and_one_request_a_second():
    assert fo_fetch.USER_AGENT == f"shunkan/{shunkan.__version__}"
    assert fo_fetch.PAUSE == 1.0


def test_requests_carry_the_shunkan_user_agent(tmp_path, bodies):
    seen = []
    run(tmp_path, fake(bodies, seen), need=1)
    assert seen and {ua for _, ua in seen} == {f"shunkan/{shunkan.__version__}"}


def test_walks_every_calendar_day_back_and_keeps_a_weekend_session(tmp_path, bodies):
    seen = []
    res = run(tmp_path, fake(bodies, seen), need=3)
    assert seen_days(seen) == [TODAY, date(2024, 8, 4), SAT, date(2024, 8, 2), date(2024, 8, 1)]
    assert fo_bhav.sessions(root=tmp_path) == DAYS
    assert res["sessions"] == 3 and res["fetched"] == 3 and res["stopped"] is None
    assert res["bytes"] == sum(fo_bhav.path_for(d, tmp_path).stat().st_size for d in DAYS)
    assert fo_bhav.status(date(2024, 8, 4), tmp_path) == "absent"
    assert fo_bhav.status(TODAY, tmp_path) == "absent"
    assert res["gaps"] == 1


def test_a_second_run_asks_again_only_for_recent_days_without_a_file(tmp_path, bodies):
    run(tmp_path, fake(bodies, []), need=3)
    seen = []
    res = run(tmp_path, fake(bodies, seen), need=3)
    assert seen_days(seen) == [TODAY, date(2024, 8, 4)]
    assert res["sessions"] == 3 and res["fetched"] == 0


def test_yesterdays_404_is_asked_again_and_lands_on_the_rerun(tmp_path, bodies):
    fri = date(2024, 8, 2)
    res = run(tmp_path, fake(bodies, [], {fo_bhav.url_for(fri): httpx.Response(404)}), need=2,
              today=SAT)
    assert res["sessions"] == 2 and fo_bhav.status(fri, tmp_path) == "absent"
    seen = []
    res = run(tmp_path, fake(bodies, seen), need=3, today=SAT)
    assert fri in seen_days(seen) and fo_bhav.status(fri, tmp_path) == "file"
    assert res["sessions"] == 3


def test_a_404_older_than_a_week_is_final(tmp_path, bodies):
    today = TODAY + timedelta(days=fo_fetch.FINAL_AFTER + 1)
    run(tmp_path, fake(bodies, []), need=3, today=today)
    assert fo_bhav.status(date(2024, 8, 4), tmp_path) == "missing"
    assert fo_bhav.status(today - timedelta(days=fo_fetch.FINAL_AFTER), tmp_path) == "absent"


def test_requests_are_spaced_by_the_pause(tmp_path, bodies):
    waits = []
    fo_fetch.fetch(fo_fetch.recent_days(TODAY), need=3, root=tmp_path, client=fake(bodies, []),
                   today=TODAY, pause=1.0, sleep=waits.append, out=lambda *a: None)
    assert len(waits) == 4 and all(0.9 < w <= 1.0 for w in waits)


@pytest.mark.parametrize("response", [httpx.Response(403), httpx.Response(200, content=DENIED),
                                      httpx.RemoteProtocolError("reset")],
                         ids=["403", "html", "reset"])
def test_a_refusal_stops_at_once_and_offers_from(tmp_path, bodies, response):
    seen, lines = [], []
    res = run(tmp_path, fake(bodies, seen, {fo_bhav.url_for(SAT): response}), need=3, lines=lines)
    assert seen_days(seen) == [TODAY, date(2024, 8, 4), SAT]
    assert res["stopped"] and "2024-08-03" in res["stopped"]
    assert fo_bhav.sessions(root=tmp_path) == []
    assert fo_bhav.status(SAT, tmp_path) == "absent"
    assert any("--from" in ln for ln in lines)


def test_a_zip_without_the_bhavcopy_columns_is_refused_and_not_saved(tmp_path, bodies):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("x.csv", "a,b\n1,2\n")
    res = run(tmp_path, fake(bodies, [], {fo_bhav.url_for(SAT): httpx.Response(200, content=buf.getvalue())}),
              need=3)
    assert res["stopped"] and "columns" in res["stopped"]
    assert fo_bhav.sessions(root=tmp_path) == []


def test_one_timeout_is_retried_and_the_second_stops(tmp_path, bodies):
    url = fo_bhav.url_for(SAT)
    seen = []
    res = run(tmp_path, fake(bodies, seen, {url: [httpx.ReadTimeout("slow"),
                                                  httpx.Response(200, content=bodies[url])]}), need=3)
    assert res["stopped"] is None and res["fetched"] == 3
    assert seen_days(seen).count(SAT) == 2

    url = fo_bhav.url_for(date(2024, 8, 2))
    special = {fo_bhav.url_for(SAT): [httpx.ReadTimeout("slow"), httpx.Response(200, content=bodies[fo_bhav.url_for(SAT)])],
               url: [httpx.ReadTimeout("slow")]}
    res = run(tmp_path / "b", fake(bodies, [], special), need=3)
    assert res["stopped"] and "2024-08-02" in res["stopped"]
    assert fo_bhav.sessions(root=tmp_path / "b") == [SAT]


def test_an_old_weekday_404_between_two_sessions_on_disk_is_final(tmp_path, bodies):
    fri, mon = date(2024, 8, 2), date(2024, 8, 5)
    today = TODAY + timedelta(days=fo_fetch.FINAL_AFTER + 1)
    res = run(tmp_path, fake(bodies, [], {fo_bhav.url_for(fri): httpx.Response(404)}),
              days=fo_fetch.since_days(date(2024, 8, 1), today), today=today)
    assert res["stopped"] is None
    assert fo_bhav.status(fri, tmp_path) == "missing"
    assert fo_bhav.status(mon, tmp_path) == "absent"


def test_a_run_that_ends_at_the_gap_stop_marks_no_weekday_missing(tmp_path, bodies):
    run(tmp_path, fake(bodies, []), need=3)
    later = date(2024, 8, 22)
    write_day(tmp_path, later, day_rows(later))
    today = later + timedelta(days=2)
    res = run(tmp_path, fake({}, []), today=today)
    assert res["stopped"] and "no file" in res["stopped"]
    weekdays = [d for d in fo_fetch.since_days(date(2024, 8, 5), today) if d.weekday() < 5]
    assert [fo_bhav.status(d, tmp_path) for d in weekdays if d != later] == \
        ["absent"] * (len(weekdays) - 1)


def test_a_long_run_of_404s_stops_instead_of_walking_forever(tmp_path):
    seen = []
    res = run(tmp_path, fake({}, seen), need=5)
    assert len(seen) == fo_fetch.GAP_LIMIT + 1
    assert res["stopped"] and "no file" in res["stopped"]


def test_since_walks_forward_to_today(tmp_path, bodies):
    seen = []
    res = run(tmp_path, fake(bodies, seen), days=fo_fetch.since_days(date(2024, 8, 1), TODAY))
    assert seen_days(seen) == [date(2024, 8, 1) + timedelta(days=i) for i in range(5)]
    assert res["sessions"] == 3 and res["stopped"] is None


def test_the_estimate_counts_weekdays_not_on_disk_by_file_era(tmp_path, bodies):
    run(tmp_path, fake(bodies, []), need=3)
    todo = fo_fetch.plan(fo_fetch.since_days(date(2024, 7, 1), TODAY), None, tmp_path)
    assert todo[0] == date(2024, 7, 1) and date(2024, 8, 1) not in todo and TODAY in todo
    assert len(todo) == 24
    legacy = sum(d < date(2024, 7, 8) for d in todo)
    assert fo_fetch.estimate_mb(todo) == pytest.approx(legacy * fo_fetch.MB_LEGACY
                                                       + (len(todo) - legacy) * fo_fetch.MB_UDIFF)
    assert fo_fetch.plan(fo_fetch.recent_days(TODAY), 3, tmp_path) == [TODAY]
    assert fo_fetch.plan(fo_fetch.recent_days(TODAY), 5, tmp_path) == [TODAY, date(2024, 7, 31)]


def test_run_prints_the_terms_and_the_size_before_the_first_request(tmp_path, bodies):
    events = []
    client = fake(bodies, events)
    fo_fetch.run(sessions=3, root=tmp_path, client=client, today=TODAY, pause=0,
                 out=lambda s: events.append(s))
    texts = [e for e in events if isinstance(e, str)]
    assert isinstance(events[0], str) and isinstance(events[1], str)
    assert "terms of use" in texts[0]
    assert "MB" in texts[1]


def test_from_dir_adds_good_zips_refuses_bad_ones_and_never_asks_the_network(tmp_path, bodies):
    src = tmp_path / "mine"
    for d in DAYS[:2]:
        write_day(src, d, day_rows(d))
    bad = src / "BhavCopy_NSE_FO_0_0_0_20240806_F_0000.csv.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("x.csv", "a,b\n1,2\n")
    (src / "notes.zip").write_bytes(b"x")
    lines = []
    res = fo_fetch.add_dir(src, root=tmp_path / "store", out=lines.append)
    assert fo_bhav.sessions(root=tmp_path / "store") == DAYS[:2]
    assert res["added"] == 2 and list(res["refused"]) == [bad.name] and res["ignored"] == 1
    res = fo_fetch.add_dir(src, root=tmp_path / "store", out=lines.append)
    assert res["added"] == 0 and res["skipped"] == 2


# --- the commands ----------------------------------------------------------------

@pytest.fixture
def home(tmp_path, monkeypatch):
    import shunkan.store.store as store

    monkeypatch.setattr(store, "STORE_DIR", tmp_path)
    monkeypatch.setattr(fo_fetch, "PAUSE", 0)
    monkeypatch.setattr(fo_fetch, "today_ist", lambda: TODAY)
    return tmp_path


def test_fo_store_on_an_empty_store_says_what_to_run(home, capsys):
    from shunkan import cli

    assert cli.main(["fo-store"]) == 1
    out = " ".join(capsys.readouterr().out.split())
    assert "shunkan fetch fo" in out and "codes" not in out


def test_fetch_fo_sessions_builds_the_store_and_the_iv_panel(home, bodies, monkeypatch):
    from shunkan import cli

    monkeypatch.setattr(fo_fetch, "make_client", lambda: fake(bodies, []))
    assert cli.main(["fetch", "fo", "--sessions", "3", "--workers", "1"]) == 0
    panel = fo_iv.load_range(DAYS[0], DAYS[-1], ["NIFTY"])
    assert sorted(set(panel["date"].dt.date)) == DAYS
    assert panel["iv"].notna().mean() > 0.9
    assert fo_iv.summary()["days"] == 3


def test_fetch_fo_from_dir_builds_without_the_network(home, tmp_path, monkeypatch):
    from shunkan import cli

    def no_network():
        raise AssertionError("--from must not open a client")

    monkeypatch.setattr(fo_fetch, "make_client", no_network)
    src = tmp_path / "mine"
    write_day(src, DAYS[0], day_rows(DAYS[0]))
    assert cli.main(["fetch", "fo", "--from", str(src), "--workers", "1"]) == 0
    assert not fo_iv.load(DAYS[0], ["NIFTY"]).empty


def test_fetch_fo_exits_1_when_nse_refuses(home, bodies, monkeypatch, capsys):
    from shunkan import cli

    monkeypatch.setattr(fo_fetch, "make_client",
                        lambda: fake(bodies, [], {fo_bhav.url_for(date(2024, 8, 2)): httpx.Response(403)}))
    assert cli.main(["fetch", "fo", "--sessions", "3", "--workers", "1"]) == 1
    assert "--from" in " ".join(capsys.readouterr().out.split())
