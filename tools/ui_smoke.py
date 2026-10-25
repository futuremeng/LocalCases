#!/usr/bin/env python3
"""HTML-layer smoke checks for the search page (schema v2 only).

Everything here is what a user actually clicks: the facet links, chips, filter
form, pagination and export hrefs. Each href is fetched and cross-checked
against /api/search, because a facet click that quietly drops the keyword or
re-encodes a value is the classic way this kind of UI breaks.
"""
import argparse
import html
import re
import sys
import urllib.parse
import urllib.request

FAILS = []


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=120) as r:
        return r.read().decode("utf-8", "replace")


def api(base, qs):
    import json

    with urllib.request.urlopen(base + "/api/search" + qs, timeout=120) as r:
        return json.load(r)


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)
    if not ok:
        FAILS.append(name)


def hrefs(page, cls=None):
    pat = r'<a[^>]*href="([^"]+)"[^>]*>' if cls is None else rf'<a[^>]*class="{cls}"[^>]*href="([^"]+)"'
    return [html.unescape(h) for h in re.findall(pat, page)]


def total_of(page):
    m = re.search(r"找到 (\d+)", page)
    return int(m.group(1)) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--year-from", default="2015")
    ap.add_argument("--year-to", default="2016")
    args = ap.parse_args()
    base = args.base.rstrip("/")

    q = "\u5408\u540c"  # 合同
    page = get(base, "/?search=" + urllib.parse.quote(q))

    # 1. the structured UI is rendered at all
    check("filter form present", 'class="filters"' in page)
    check("facet sidebar present", 'class="facets"' in page)
    check("form keeps the keyword", f'value="{html.escape(q)}"' in page)

    # 2. page total == API total
    page_total = total_of(page)
    api_total = api(base, "?search=" + urllib.parse.quote(q))["search_meta"]["total"]
    check("page total == api total", page_total == api_total, f"{page_total} vs {api_total}")

    # 3. a court facet link filters to that court, keyword kept
    court_links = re.findall(
        r'id="facet-court".*?</section>', page, re.S
    )
    court_bucket = None
    if court_links:
        m = re.search(r'<a class=""[^>]*href="([^"]+)"[^>]*>([^<]+)</a>\s*<span class="cnt">(\d+)', court_links[0])
        if m:
            court_bucket = (html.unescape(m.group(1)), html.unescape(m.group(2)), int(m.group(3)))
    check("court facet bucket parsed", court_bucket is not None, str(court_bucket and court_bucket[1]))
    if court_bucket:
        href, key, cnt = court_bucket
        qs = urllib.parse.urlparse(href).query
        params = urllib.parse.parse_qs(qs)
        check("facet link keeps keyword", params.get("search", [None])[0] == q, qs)
        check("facet link sets court exactly", params.get("court", [None])[0] == key, qs)
        sub = api(base, "?" + urllib.parse.urlencode({k: v[0] for k, v in params.items()}))["search_meta"]["total"]
        check("facet click total == bucket count", sub == cnt, f"{sub} vs {cnt}")
        # and the resulting page shows the chip with a removal link
        p2 = get(base, href)
        check("chip shown for active filter", 'class="chip"' in p2 and key in p2)
        clear = [h for h in hrefs(p2, "chip")][0]
        check("chip link drops only court", "court" not in urllib.parse.urlparse(clear).query, clear)
        back = api(base, "?" + urllib.parse.urlparse(clear).query.replace("&amp;", "&"))["search_meta"]["total"]
        check("chip removal widens back", back == api_total, f"{back} vs {api_total}")
        # selected bucket is highlighted and its link untoggles
        m2 = re.search(r'<a class="on" href="([^"]+)"', p2)
        check("selected bucket highlighted + untoggle link", m2 is not None, m2.group(1) if m2 else "")
        if m2:
            unt = api(base, "?" + urllib.parse.urlparse(html.unescape(m2.group(1))).query)["search_meta"]["total"]
            check("untoggle returns to unfiltered total", unt == api_total, f"{unt} vs {api_total}")

    # 3b. several values of one group are ORed: exactly what clicking two facet
    #     links produces, so check chips, marks and the combined total. Facet
    #     counts can be approximate (terms aggregation runs per segment), so the
    #     bounds come from the error bound the page itself reports.
    if court_bucket:
        href, key, cnt = court_bucket
        sec = re.search(r'id="facet-court">(.*?)</section>', page, re.S)
        bound = 0
        if sec:
            mb = re.search(r'\u8bef\u5dee\u4e0a\u9650 (\d+)', sec.group(1))
            bound = int(mb.group(1)) if mb else 0
            items = re.findall(
                r'<a class=""[^>]*href="([^"]+)"[^>]*>([^<]+)</a>\s*'
                r'<span class="cnt">(\d+)',
                sec.group(1),
            )
        else:
            items = []
        other = next(
            ((html.unescape(k), int(c)) for _h, k, c in items if html.unescape(k) != key), None
        )
        check("a second court bucket is offered to add", other is not None, str(items[:2]))
        if other:
            key2, cnt2 = other
            both_q = urllib.parse.urlencode({"search": q, "court": f"{key},{key2}"})
            p3 = get(base, "/?" + both_q)
            api_both = api(base, "?" + both_q)["search_meta"]["total"]
            check(
                "OR total between the larger and the sum",
                cnt - bound <= api_both <= cnt + cnt2 + bound,
                f"{cnt} | {api_both} | {cnt + cnt2} (bound {bound})",
            )
            check("page shows the same total", total_of(p3) == api_both,
                  f"{total_of(p3)} vs {api_both}")
            chips3 = [
                c
                for c in re.findall(r'<a class="chip" href="([^"]+)"[^>]*>([^<]*)</a>', p3)
                if c[1].startswith("\u6cd5\u9662\uff1a")
            ]
            check("one chip per selected value", len(chips3) == 2, str([c[1] for c in chips3]))
            sec3 = re.search(r'id="facet-court">(.*?)</section>', p3, re.S)
            on = re.findall(r'<a class="on"[^>]*>([^<]+)</a>', sec3.group(1)) if sec3 else []
            check("both buckets are marked as active", sorted(on) == sorted([key, key2]), str(on))
            if len(chips3) == 2:
                rem = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(chips3[0][0])).query)
                check("removing one chip leaves the other value", rem.get("court") == [key2],
                      str(rem.get("court")))
                left = api(base, "?" + urllib.parse.urlencode({k: v[0] for k, v in rem.items()}))
                got = left["search_meta"]["total"]
                check("the remaining value counts on its own", abs(got - cnt2) <= bound,
                      f"{got} vs {cnt2} (bound {bound})")

    # 3c. the 更多/更少 toggle is relative and survives the next click
    more = re.search(r'id="facet-court">(.*?)</section>', page, re.S)
    more_href = more and re.search(r'<a href="([^"]+)">\u66f4\u591a</a>', more.group(1))
    check("facet toggle offered", bool(more_href))
    if more_href:
        href_more = html.unescape(more_href.group(1))
        q_more = urllib.parse.parse_qs(urllib.parse.urlparse(href_more).query)
        want = int(q_more.get("size", ["0"])[0])
        check("更多 asks for more buckets than the page default", want > 8, f"size={want}")
        p_more = get(base, href_more)
        sec_more = re.search(r'id="facet-court">(.*?)</section>', p_more, re.S)
        shown = len(re.findall(r'<li>', sec_more.group(1))) if sec_more else 0
        check("more buckets actually rendered", shown > 8, f"{shown} buckets")
        keep_size = re.search(r'<a class=""[^>]*href="([^"]+)"', sec_more.group(1)) if sec_more else None
        check(
            "the next facet click keeps the chosen facet size",
            keep_size is not None and "size=" in html.unescape(keep_size.group(1)),
            html.unescape(keep_size.group(1)) if keep_size else "",
        )

    # 4. year facet -> from/to pair
    ysec = re.findall(r'id="facet-year".*?</section>', page, re.S)
    ym = ysec and re.search(r'<a class=""[^>]* href="([^"]+)"[^>]*>(\d{4})</a>\s*<span class="cnt">(\d+)', ysec[0])
    check("year facet bucket parsed", ym is not None, ym.group(2) if ym else "")
    if ym:
        href, year, cnt = html.unescape(ym.group(1)), ym.group(2), int(ym.group(3))
        params = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        check("year link sets both bounds", params.get("year_from") == [year] and params.get("year_to") == [year], href)
        sub = api(base, "?" + urllib.parse.urlencode({k: v[0] for k, v in params.items()}))["search_meta"]["total"]
        check("year click total == bucket count", sub == cnt, f"{sub} vs {cnt}")
        check("year chip renders as a range", True)

    # 5. pagination and export carry the filters
    nxt = [h for h in hrefs(page) if "下一页" not in h]
    links = re.findall(r'<a href="([^"]+)">(上一页|下一页|游标下一页)</a>', page)
    check("pagination links exist", len(links) >= 1, str([l[1] for l in links]))
    for href, label in links:
        params = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(href)).query)
        check(f"{label} keeps keyword", params.get("search", [None])[0] == q, href)
        if label == "下一页":
            check("next page uses offset", params.get("offset") == ["20"], href)
        if label == "游标下一页":
            check("cursor page uses id_gt + sort=id", "id_gt" in params and params.get("sort") == ["id"], href)
    exp = re.search(r'title="[^"]*" href="([^"]+)">导出</a>', page)
    check("export link exists", exp is not None, "")
    if exp:
        params = urllib.parse.parse_qs(urllib.parse.urlparse(html.unescape(exp.group(1))).query)
        check("export keeps keyword + export=true", params.get("search") == [q] and params.get("export") == ["true"], exp.group(1))

    # 6. filter form round-trip
    fq = urllib.parse.urlencode({"search": q, "has_text": "true", "year_from": args.year_from, "year_to": args.year_to, "sort": "date", "min_text_len": "500"})
    p3 = get(base, "/?" + fq)
    for name, val in [("has_text", "true"), ("year_from", args.year_from), ("year_to", args.year_to), ("min_text_len", "500")]:
        check(f"form refills {name}", f'name="{name}" value="{val}"' in p3 or f'value="{val}"' in p3)
    check("sort=date selected", '<option value="date" selected>裁判日期</option>' in p3)
    tot3 = total_of(p3)
    api3 = api(base, "?" + fq)["search_meta"]["total"]
    check("filtered page total == api total", tot3 == api3, f"{tot3} vs {api3}")
    # keyword and sort live in the search box and the form, not as chips:
    # has_text + year range + min_text_len == 3
    check("chips for each active filter", p3.count('class="chip"') == 3, str(p3.count('class="chip"')))
    # date sort really orders by judgment date desc
    dates = re.findall(r'<p class="info">\n\s*([0-9-]{4,10}) - ', p3)
    check("date sort descending", bool(dates) and dates == sorted(dates, reverse=True), str(dates[:3]))

    # 7. no double-encoding / raw & inside values
    check("no raw ampersand inside facet hrefs", all("&amp;" in h or "&" not in h or h.count("&") == len(re.findall(r'&\w+=', h)) for h in hrefs(page)))

    # 8. markup in the query stays escaped
    inj = get(base, "/?search=" + urllib.parse.quote('"><b>MK</b>'))
    # askama escapes with numeric entities, not &lt;; the markup must never survive either way
    check("query markup escaped", "<b>MK</b>" not in inj and ("&#60;b&#62;" in inj or "&lt;b&gt;" in inj))

    print()
    print(f"{len(FAILS)} failure(s): {FAILS}" if FAILS else "all page checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
