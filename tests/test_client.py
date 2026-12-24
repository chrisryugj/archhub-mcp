"""client.py — 입력검증·응답파싱·fetch_all 절단 단위테스트.

실제 네트워크는 monkeypatch로 차단한다. ArchHubClient 인스턴스화는
PublicDataReader 메타(meta_dict)만 쓰므로 네트워크 없이 가능하다.
"""

import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from archhub import client as client_mod
from archhub.client import ArchHubClient, MAX_FETCH_ROWS, MAX_NUM_ROWS
from archhub.errors import ArchHubError, NO_KEY, INVALID_PARAM, API_ERROR


class FakeResp:
    def __init__(self, json_data=None, text="", status=200, raise_json=False):
        self._j = json_data
        self.text = text
        self.status_code = status
        self._raise = raise_json

    def json(self):
        if self._raise:
            raise ValueError("not json")
        return self._j


def _resp(j):
    return {"response": j}


# ---- find_region ----

def _bdong_client():
    """네트워크 없이 find_region을 테스트하기 위한 합성 법정동 테이블 주입."""
    c = ArchHubClient("k")
    c._bdong = pd.DataFrame([
        {"시도명": "서울특별시", "시군구명": "광진구", "읍면동명": "자양동", "동리명": "",
         "법정동코드": "1121510500"},
        {"시도명": "부산광역시", "시군구명": "해운대구", "읍면동명": "우동", "동리명": "",
         "법정동코드": "2635010100"},
    ])
    return c


def test_find_region_matches_on_sido_name():
    # 시도명(서울)을 포함한 자연스러운 입력도 매칭되어야 함(회귀: haystack에 시도명 누락 버그)
    c = _bdong_client()
    res = c.find_region("서울 광진구 자양동")
    assert len(res) == 1
    assert res.iloc[0]["sigungu_code"] == "11215"
    assert res.iloc[0]["bdong_code"] == "10500"


def test_find_region_and_terms_narrow():
    c = _bdong_client()
    assert len(c.find_region("광진구")) == 1
    assert len(c.find_region("서울 해운대구")) == 0  # 시도+시군구 AND 불일치


def test_find_region_regex_special_chars_no_crash():
    # 검색어가 정규식으로 해석되면 괄호·별표 등에서 re.error 크래시 → regex=False 리터럴 매칭
    c = _bdong_client()
    assert len(c.find_region("자양동(")) == 0   # 크래시 없이 0건
    assert len(c.find_region("서울 *")) == 0
    assert len(c.find_region("자양동")) == 1    # 정상 검색은 그대로


# ---- 전남광주통합특별시 코드 덧씌우기 (이슈 #2) ----

def _reorg_client(monkeypatch):
    """원본 법정동 JSON(열 지향, 2024-08 기준 종전 코드)을 합성해 bdong_table()의 덧씌우기를 탄다."""
    rows = [
        ("서울특별시", "광진구", "자양동", "", "1121510500"),
        ("광주광역시", "", "", "", "2900000000"),
        ("광주광역시", "서구", "치평동", "", "2914012000"),
        ("전라남도", "", "", "", "4600000000"),
        ("전라남도", "순천시", "연향동", "", "4615011400"),
        ("전라남도", "고흥군", "고흥읍", "고소리", "4677025021"),
    ]
    cols = ["시도명", "시군구명", "읍면동명", "동리명", "법정동코드"]
    data = {c: {str(i): r[j] for i, r in enumerate(rows)} for j, c in enumerate(cols)}
    data["말소일자"] = {str(i): None for i in range(len(rows))}
    c = ArchHubClient("k")
    monkeypatch.setattr(c, "_load_bdong_json", lambda: {"name": "test", "data": data})
    return c


def test_reorg_returns_codes_archhub_accepts(monkeypatch):
    # 실측: 순천 연향동 46150/11400 → 0건, 12150/11400 → 2,234건 (대지위치 '전남광주통합특별시 순천시 연향동')
    c = _reorg_client(monkeypatch)
    r = c.find_region("순천시 연향동").iloc[0]
    assert (r["sigungu_code"], r["bdong_code"], r["시도명"]) == ("12150", "11400", "전남광주통합특별시")
    r = c.find_region("서구 치평동").iloc[0]
    assert (r["sigungu_code"], r["bdong_code"]) == ("12240", "12000")
    r = c.find_region("고흥군 고소리").iloc[0]
    assert (r["sigungu_code"], r["bdong_code"]) == ("12740", "25021")   # 리 단위도 뒤 5자리 유지
    r = c.find_region("자양동").iloc[0]
    assert (r["sigungu_code"], r["bdong_code"]) == ("11215", "10500")   # 다른 시도는 그대로


def test_reorg_old_and_new_names_both_found(monkeypatch):
    c = _reorg_client(monkeypatch)
    for kw in ("전라남도 순천시 연향동", "전남 순천시 연향동", "전남광주통합특별시 순천시 연향동",
               "광주광역시 서구 치평동", "광주 서구 치평동"):
        assert len(c.find_region(kw)) == 1, kw
    assert len(c.find_region("광주광역시 순천시")) == 0   # 옛 시도명이 다른 옛 시도 지역으로 새지 않음
    # 시도 행 2개(29·46)는 1200000000 하나로 합친다
    assert (c.find_region("전남광주통합특별시")["법정동코드"] == "1200000000").sum() == 1


# ---- 입력검증 ----

def test_query_requires_service_key():
    with pytest.raises(ArchHubError) as e:
        ArchHubClient("").query("ledger", "표제부", "1", "1")
    assert e.value.code == NO_KEY


def test_query_rejects_unknown_kind():
    with pytest.raises(ArchHubError) as e:
        ArchHubClient("k").query("nope", "표제부", "1", "1")
    assert e.value.code == INVALID_PARAM


def test_query_rejects_unknown_type():
    with pytest.raises(ArchHubError) as e:
        ArchHubClient("k").query("ledger", "없는유형", "11215", "10500")
    assert e.value.code == INVALID_PARAM


@pytest.mark.parametrize("sg,bd", [("1", "10500"), ("11215", "abc"), ("112150", "10500"), ("", "10500")])
def test_query_rejects_malformed_codes(sg, bd):
    # #7: 5자리 숫자가 아니면 외부 API 호출 전에 INVALID_PARAMETER로 차단
    with pytest.raises(ArchHubError) as e:
        ArchHubClient("k").query("ledger", "표제부", sg, bd)
    assert e.value.code == INVALID_PARAM


def test_query_rejects_fullwidth_digit_codes():
    # 전각 숫자('１１２１５')는 str.isdigit()=True지만 API에선 무효 → isascii 동시 검사로 차단
    with pytest.raises(ArchHubError) as e:
        ArchHubClient("k").query("ledger", "표제부", "１１２１５", "10500")
    assert e.value.code == INVALID_PARAM


def test_query_rejects_page_over_limit(monkeypatch):
    # 100페이지 초과는 조용한 클램프 대신 명시 에러(잘못된 페이지를 100페이지 결과로 오인 방지)
    c = ArchHubClient("k")
    monkeypatch.setattr(c, "_request_page", lambda url, params: (pd.DataFrame([{"x": 1}]), 1))
    with pytest.raises(ArchHubError) as e:
        c.query("ledger", "표제부", "11215", "10500", page_no=101, translate=False)
    assert e.value.code == INVALID_PARAM
    # 경계값 100은 허용
    df, _ = c.query("ledger", "표제부", "11215", "10500", page_no=100, translate=False)
    assert len(df) == 1


def test_query_upgrades_http_to_https(monkeypatch):
    # #4: meta_dict의 http 엔드포인트를 https로 승격해 호출
    c = ArchHubClient("k")
    seen = {}

    def capture(url, params):
        seen["url"] = url
        return pd.DataFrame([{"x": 1}]), 1

    monkeypatch.setattr(c, "_request_page", capture)
    c.query("ledger", "표제부", "11215", "10500", translate=False)
    assert seen["url"].startswith("https://")


def test_fetch_all_stops_at_max_pages(monkeypatch):
    # #3: total이 무한정이어도 페이지 상한에서 멈춰 워커 폭주 방지
    c = ArchHubClient("k")
    monkeypatch.setattr(client_mod.time, "sleep", lambda *a: None)
    calls = {"n": 0}

    def capture(url, params):
        calls["n"] += 1
        return pd.DataFrame([{"x": i} for i in range(100)]), 10_000_000

    monkeypatch.setattr(c, "_request_page", capture)
    c.query("ledger", "표제부", "11215", "10500", fetch_all=True, translate=False)
    assert calls["n"] <= client_mod.MAX_FETCH_PAGES


def test_daily_cap_blocks_when_exceeded(monkeypatch):
    # #1: 일일 호출 캡 초과 시 EXTERNAL_API_ERROR로 차단
    # (페이지마다 다른 pageNo를 줘 응답 캐시를 우회 — 외부 호출 3회 강제)
    monkeypatch.setattr(client_mod, "DAILY_CALL_CAP", 2)
    c = ArchHubClient("k")
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 1, "items": {"item": [{"a": 1}]}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    c._request_page("http://x", {"pageNo": 1})
    c._request_page("http://x", {"pageNo": 2})
    with pytest.raises(ArchHubError) as e:
        c._request_page("http://x", {"pageNo": 3})
    assert e.value.code == API_ERROR


# ---- _request_page 파싱 ----

def test_request_page_parses_list_items(monkeypatch):
    c = ArchHubClient("k")
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 2, "items": {"item": [{"a": 1}, {"a": 2}]}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    df, total = c._request_page("http://x", {})
    assert total == 2 and len(df) == 2


def test_request_page_empty_data_is_not_error(monkeypatch):
    # 건축HUB는 데이터 없어도 resultCode=00 + totalCount=0 으로 준다 (실측)
    c = ArchHubClient("k")
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 0, "items": {"item": []}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    df, total = c._request_page("http://x", {})
    assert total == 0 and len(df) == 0


def test_request_page_single_dict_item(monkeypatch):
    c = ArchHubClient("k")
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 1, "items": {"item": {"a": 1}}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    df, total = c._request_page("http://x", {})
    assert total == 1 and len(df) == 1


def test_request_page_bad_result_code_raises(monkeypatch):
    c = ArchHubClient("k")
    j = _resp({"header": {"resultCode": "30", "resultMsg": "SERVICE KEY ERROR"}, "body": {}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    with pytest.raises(ArchHubError) as e:
        c._request_page("http://x", {})
    assert e.value.code == API_ERROR


def test_request_page_non_json_raises(monkeypatch):
    # 인증실패 시 HTTP 401 text/plain 'Unauthorized' (실측) → 파싱실패 에러
    c = ArchHubClient("k")
    monkeypatch.setattr(c._session, "get",
                        lambda *a, **k: FakeResp(text="Unauthorized", status=401, raise_json=True))
    with pytest.raises(ArchHubError) as e:
        c._request_page("http://x", {})
    assert e.value.code == API_ERROR
    assert "401" in str(e.value)


def test_request_page_timeout_raises(monkeypatch):
    c = ArchHubClient("k")

    def boom(*a, **k):
        raise client_mod.requests.Timeout()

    monkeypatch.setattr(c._session, "get", boom)
    with pytest.raises(ArchHubError) as e:
        c._request_page("http://x", {})
    assert e.value.code == API_ERROR


# ---- query: 페이징/절단 ----

def test_query_single_page(monkeypatch):
    c = ArchHubClient("k")
    monkeypatch.setattr(c, "_request_page", lambda url, params: (pd.DataFrame([{"x": 1}]), 1))
    df, total = c.query("ledger", "표제부", "11215", "10500", translate=False)
    assert total == 1 and len(df) == 1


def test_query_caps_num_rows(monkeypatch):
    # num_rows>100 요청 시 서버 상한(100)으로 캡되어 numOfRows 파라미터에 반영
    c = ArchHubClient("k")
    seen = {}

    def capture(url, params):
        seen["rows"] = params["numOfRows"]
        return pd.DataFrame([{"x": 1}]), 1

    monkeypatch.setattr(c, "_request_page", capture)
    c.query("ledger", "표제부", "11215", "10500", num_rows=500, translate=False)
    assert seen["rows"] == MAX_NUM_ROWS == 100


def test_fetch_all_truncates_at_max_rows(monkeypatch):
    # 큰 동(total>MAX_FETCH_ROWS)은 행 상한까지만 수집 — #2 회귀방지
    c = ArchHubClient("k")
    monkeypatch.setattr(client_mod.time, "sleep", lambda *a: None)
    page = pd.DataFrame([{"x": i} for i in range(100)])
    monkeypatch.setattr(c, "_request_page", lambda url, params: (page, 50000))
    df, total = c.query("ledger", "표제부", "11215", "10500", fetch_all=True, translate=False)
    assert total == 50000
    assert len(df) == MAX_FETCH_ROWS  # 10000에서 절단


def test_fetch_all_stops_when_collected_all(monkeypatch):
    # total을 다 받으면 상한 전에 종료
    c = ArchHubClient("k")
    monkeypatch.setattr(client_mod.time, "sleep", lambda *a: None)
    page = pd.DataFrame([{"x": i} for i in range(100)])
    monkeypatch.setattr(c, "_request_page", lambda url, params: (page, 250))
    df, total = c.query("ledger", "표제부", "11215", "10500", fetch_all=True, translate=False)
    assert total == 250 and len(df) == 300  # 100*3페이지 (got>=total에서 멈춤)


# ---- API 호출 카운터(공용키 한도 관측용) ----

def test_api_calls_counts_external_requests(monkeypatch):
    c = ArchHubClient("k")
    assert c.api_calls == 0
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 1, "items": {"item": [{"a": 1}]}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    c._request_page("http://x", {"pageNo": 1})
    c._request_page("http://x", {"pageNo": 2})  # 다른 페이지 → 캐시 미스 → 외부 호출
    assert c.api_calls == 2  # 페이지(외부 호출)당 1 증가


# ---- 응답 TTL 캐시 ----

def _ok_resp(n=1, total=None):
    return _resp({"header": {"resultCode": "00"},
                  "body": {"totalCount": total if total is not None else n,
                           "items": {"item": [{"a": i} for i in range(n)]}}})


def test_cache_hit_skips_external_call(monkeypatch):
    # 동일 키 재요청은 캐시에서 응답 — 외부 호출·일일 캡 미산입
    c = ArchHubClient("k")
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(_ok_resp(2)))
    df1, t1 = c._request_page("http://x", {"pageNo": 1})
    df2, t2 = c._request_page("http://x", {"pageNo": 1})
    assert c.api_calls == 1                  # 두 번째는 캐시 히트
    assert t1 == t2 == 2 and len(df2) == 2
    assert df1.equals(df2)


def test_cache_hit_not_counted_in_daily_cap(monkeypatch):
    # 캐시 히트는 일일 캡 카운트에 미산입 — 캡 1이어도 같은 키 반복은 통과
    monkeypatch.setattr(client_mod, "DAILY_CALL_CAP", 1)
    c = ArchHubClient("k")
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(_ok_resp(1)))
    c._request_page("http://x", {"pageNo": 1})
    c._request_page("http://x", {"pageNo": 1})  # 캐시 히트 → 캡 초과 아님
    assert c._calls_today == 1


def test_cache_expires_after_ttl(monkeypatch):
    c = ArchHubClient("k")
    c._cache.ttl = -1  # 즉시 만료
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(_ok_resp(1)))
    c._request_page("http://x", {"pageNo": 1})
    c._request_page("http://x", {"pageNo": 1})
    assert c.api_calls == 2  # 만료 후 재요청


def test_cache_does_not_store_empty_results(monkeypatch):
    # 빈 결과(일시 장애 가능)는 캐시하지 않음 — 다음 요청은 다시 외부 호출
    c = ArchHubClient("k")
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 0, "items": {"item": []}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    c._request_page("http://x", {"pageNo": 1})
    c._request_page("http://x", {"pageNo": 1})
    assert c.api_calls == 2


def test_cache_key_excludes_service_key(monkeypatch):
    # serviceKey만 다른 동일 조회는 같은 캐시 항목 사용(키는 캐시 키에서 제외)
    c = ArchHubClient("k")
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(_ok_resp(1)))
    c._request_page("http://x", {"pageNo": 1, "serviceKey": "A"})
    c._request_page("http://x", {"pageNo": 1, "serviceKey": "B"})
    assert c.api_calls == 1


def test_ttl_cache_lru_eviction():
    cache = client_mod._TTLCache(maxsize=2, ttl=3600)
    cache.set("a", 1)
    cache.set("b", 2)
    assert cache.get("a") == 1   # a를 최근 사용으로 갱신
    cache.set("c", 3)            # maxsize 초과 → 가장 오래 안 쓴 b 퇴출
    assert cache.get("b") is None
    assert cache.get("a") == 1 and cache.get("c") == 3


def test_cache_byte_budget_accounts_for_lru_replacement_and_expiry():
    limit = sys.getsizeof(b"abc") * 2
    cache = client_mod._TTLCache(max_bytes=limit)
    cache.set("a", b"abc")
    cache.set("b", b"abc")
    cache.set("a", b"ab")
    assert cache._bytes == limit - 1
    cache.set("c", b"abc")
    assert cache.get("b") is None
    assert cache.get("a") == b"ab"
    cache.set("c", b"x" * (limit + 1))
    assert cache.get("c") is None
    assert cache.get("a") == b"ab"
    cache.ttl = -1
    assert cache.get("a") is None
    assert cache._bytes == 0


def test_page_cache_round_trip_isolates_nested_data(monkeypatch):
    c = ArchHubClient("k")
    row = {"name": "자양동", "code": "0012", "area": 0.125, "misc": [None, 1]}
    j = _resp({"header": {"resultCode": "00"},
               "body": {"totalCount": 52, "items": {"item": row}}})
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(j))
    df, _ = c._request_page("http://x", {})
    df.at[0, "misc"][1] = 9
    copy, total = c._request_page("http://x", {})
    assert copy.to_dict("records") == [{**row, "misc": [None, 1]}]
    assert c.api_calls == 1 and total == 52
    assert isinstance(c._cache.get(("http://x", ())), bytes)


def test_concurrent_region_initialization_shares_table(monkeypatch):
    c = _reorg_client(monkeypatch)
    original = c._load_bdong_json
    entered, release = threading.Event(), threading.Event()

    def load():
        entered.set()
        assert release.wait(5)
        return original()

    monkeypatch.setattr(c, "_load_bdong_json", load)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(c.bdong_table)
        assert entered.wait(5)
        second = pool.submit(c.bdong_table)
        release.set()
        assert first.result() is second.result()


def test_bulk_queue_respects_deadline_and_does_not_block_single_pages(monkeypatch):
    c = ArchHubClient("k")
    monkeypatch.setattr(client_mod, "FETCH_ALL_DEADLINE_S", 0)
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(_ok_resp()))
    args = ("ledger", "표제부", "11215", "10500")
    with c._bulk_slots, c._bulk_slots:
        with pytest.raises(ArchHubError, match="대기"):
            c.query(*args, fetch_all=True)
        assert c.api_calls == 0
        assert c.query(*args, translate=False)[1] == 1


def test_bulk_query_releases_slot_on_error(monkeypatch):
    c = ArchHubClient("k")
    monkeypatch.setattr(c._session, "get", lambda *a, **k: FakeResp(raise_json=True))
    with pytest.raises(ArchHubError):
        c.query("ledger", "표제부", "11215", "10500", fetch_all=True)
    assert c._bulk_slots.acquire(blocking=False)
    assert c._bulk_slots.acquire(blocking=False)
    assert not c._bulk_slots.acquire(blocking=False)
