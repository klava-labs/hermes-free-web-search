import asyncio
import unittest

from router_core import KlavaWebRouterCore, canonical_url, merge_ranked


class FakeProvider:
    def __init__(self, name, search_hits=None, extract_rows=None, fail=False):
        self.NAME = name
        self.search_hits = search_hits or []
        self.extract_rows = extract_rows or []
        self.fail = fail
        self.search_calls = 0
        self.extract_calls = []

    def search(self, query, limit=5):
        self.search_calls += 1
        if self.fail:
            raise RuntimeError("boom")
        return {"success": True, "data": {"web": self.search_hits[:limit]}}

    def extract(self, urls, **kwargs):
        self.extract_calls.append(list(urls))
        if self.fail:
            raise RuntimeError("boom")
        wanted = set(urls)
        return [row for row in self.extract_rows if row.get("url") in wanted]


class AsyncFakeProvider:
    def __init__(self, name, extract_rows=None, fail=False):
        self.NAME = name
        self.extract_rows = extract_rows or []
        self.fail = fail
        self.extract_calls = []

    async def extract(self, urls, **kwargs):
        self.extract_calls.append(list(urls))
        if self.fail:
            raise RuntimeError("boom")
        wanted = set(urls)
        return [row for row in self.extract_rows if row.get("url") in wanted]


class DenyBudget:
    def __init__(self):
        self.spends = []

    def can_spend(self, credits):
        return False

    def spend(self, credits):
        self.spends.append(credits)


class AllowBudget(DenyBudget):
    def can_spend(self, credits):
        return True


def hit(url, title="Relevant title", description="Relevant description"):
    return {"url": url, "title": title, "description": description}


class RouterTests(unittest.TestCase):
    def make_router(self, primary, cross=None, rescue=None, extract_primary=None, fallbacks=()):
        return KlavaWebRouterCore(
            primary,
            cross or FakeProvider("cross"),
            rescue or FakeProvider("rescue"),
            extract_primary or FakeProvider("extract-primary"),
            fallbacks,
        )

    def test_canonical_url_removes_tracking_and_fragment(self):
        value = canonical_url("HTTPS://WWW.Example.com/a/?utm_source=x&b=2#frag")
        self.assertEqual(value, "https://example.com/a?b=2")

    def test_site_filter_is_strict(self):
        primary = FakeProvider("parallel", [
            hit("https://evil.example/article", "Telegram Bot API docs"),
            hit("https://core.telegram.org/bots/api", "Telegram Bot API"),
        ])
        cross = FakeProvider("exa", [hit("https://sub.core.telegram.org/guide", "Telegram guide")])
        router = self.make_router(primary, cross)
        result = router.search("site:core.telegram.org Telegram Bot API", 5)
        urls = [row["url"] for row in result["data"]["web"]]
        self.assertTrue(urls)
        self.assertTrue(all("core.telegram.org" in url for url in urls))
        self.assertNotIn("https://evil.example/article", urls)

    def test_site_filter_strips_path_before_host_match(self):
        primary = FakeProvider("parallel", [
            hit("https://core.telegram.org/bots/api#getfile", "Telegram Bot API getFile"),
        ])
        router = self.make_router(primary)
        result = router.search('site:core.telegram.org/bots/api "getFile"', 1)
        self.assertEqual(result["data"]["web"][0]["url"], "https://core.telegram.org/bots/api")

    def test_known_authority_adds_strict_source_site(self):
        primary = FakeProvider("parallel", [
            hit("https://blog.example/bot-api", "Bot API guide", "third-party tutorial"),
            hit("https://www.core.telegram.org/bots/api/", "Telegram Bot API", "official documentation"),
        ])
        router = self.make_router(primary)
        result = router.search("official telegram bot api", 1)
        self.assertEqual(result["data"]["router"]["site_filter"], "core.telegram.org")
        self.assertEqual(result["data"]["web"][0]["url"], "https://core.telegram.org/bots/api")

    def test_general_news_query_is_not_locked_to_official_domain(self):
        primary = FakeProvider("parallel", [
            hit("https://independent.example/ai-news", "OpenAI news", "independent coverage"),
            hit("https://openai.com/news", "OpenAI", "company news"),
            hit("https://example.org/analysis", "OpenAI analysis", "research"),
        ])
        router = self.make_router(primary)
        result = router.search("news about OpenAI", 3)
        self.assertIsNone(result["data"]["router"]["site_filter"])
        self.assertTrue(any("independent.example" in row["url"] for row in result["data"]["web"]))

    def test_authoritative_query_cross_checks_with_free_index_before_precision(self):
        primary = FakeProvider("parallel", [
            hit("https://one.example/a", "Official Python documentation", "Python TaskGroup"),
            hit("https://two.example/b", "Python TaskGroup", "documentation"),
            hit("https://three.example/c", "Python asyncio", "TaskGroup docs"),
        ])
        precision = FakeProvider("tavily", [hit("https://never.called", "Never called")])
        free_index = FakeProvider("keenable", [hit("https://docs.python.org/3/library/asyncio-task.html", "Python TaskGroup documentation")])
        router = self.make_router(primary, precision, free_index)
        result = router.search("official Python TaskGroup documentation", 5)
        self.assertEqual((free_index.search_calls, precision.search_calls), (1, 0))
        self.assertTrue(result["data"]["router"]["cross_checked"])

    def test_precision_is_spent_only_when_both_free_indexes_are_weak(self):
        primary = FakeProvider("parallel", [hit("https://one.example/a", "Unrelated")])
        free_index = FakeProvider("keenable", [])
        precision = FakeProvider("tavily", [
            hit("https://docs.python.org/3/library/asyncio-task.html", "Python TaskGroup documentation", "asyncio TaskGroup"),
            hit("https://docs.python.org/3/library/asyncio.html", "Python asyncio documentation", "TaskGroup"),
            hit("https://peps.python.org/pep-0654/", "Python TaskGroup exceptions", "asyncio"),
        ])
        budget = AllowBudget()
        router = KlavaWebRouterCore(primary, precision, free_index, FakeProvider("extract"), [], budget)
        result = router.search("Python asyncio TaskGroup documentation", 5)
        self.assertEqual((free_index.search_calls, precision.search_calls, budget.spends), (1, 1, [1]))
        self.assertTrue(any("docs.python.org" in row["url"] for row in result["data"]["web"]))

    def test_weak_results_trigger_rescue(self):
        primary = FakeProvider("parallel", [hit("https://one.example/a", "Unrelated")])
        cross = FakeProvider("exa", [])
        rescue = FakeProvider("keenable", [
            hit("https://good.example/a", "Python TaskGroup documentation", "asyncio TaskGroup"),
            hit("https://good.example/b", "TaskGroup examples", "Python asyncio"),
            hit("https://good.example/c", "Structured concurrency", "Python TaskGroup"),
        ])
        router = self.make_router(primary, cross, rescue)
        result = router.search("Python asyncio TaskGroup documentation", 5)
        self.assertEqual(rescue.search_calls, 1)
        self.assertTrue(any("good.example" in row["url"] for row in result["data"]["web"]))

    def test_junk_without_topical_consensus_triggers_second_index(self):
        primary = FakeProvider("parallel", [
            hit("https://github.com/NousResearch/hermes-agent/releases", "Releases · NousResearch/hermes-agent", "Hermes Agent release notes"),
            hit("https://translate.google.com/", "Google Translate", "Translate text and documents"),
            hit("https://wpaste.io/", "wPaste", "Share code snippets online"),
        ])
        free_index = FakeProvider("keenable", [hit("https://hermes-agent.nousresearch.com/docs/releases", "Hermes Agent releases", "NousResearch Hermes Agent v0.21.5 release")])
        router = self.make_router(primary, rescue=free_index)
        router.search("Hermes Agent NousResearch new release", 5)
        self.assertEqual(free_index.search_calls, 1)

    def test_inflected_matches_do_not_trigger_second_index(self):
        primary = FakeProvider("parallel", [
            hit("https://one.example/a", "Integrating a brand into gaming: cases", "retail"),
            hit("https://two.example/b", "Branded integration: a review", "marketplaces"),
            hit("https://three.example/c", "How branding enters gamification", "analysis"),
        ])
        free_index = FakeProvider("keenable", [])
        router = self.make_router(primary, rescue=free_index)
        router.search("brands gaming integrations reviews", 5)
        self.assertEqual(free_index.search_calls, 0)

    def test_ranking_keeps_primary_order_for_inflection_only_matches(self):
        merged = merge_ranked("Scooter games for brands advertising", [("parallel", [
            hit("https://first.example/a", "Scooter advertised in a branded campaign", "Grocery delivery service"),
            hit("https://x.example/b", "Quarterly report", "retail"),
            hit("https://y.example/c", "Market news", "overview"),
            hit("https://last.example/d", "Scooter brand Whoosh joins the gaming world", "Electric scooters and in-game ads"),
        ])], 5)
        self.assertIn("first.example", merged[0]["url"])

    def test_merge_deduplicates_and_records_provenance(self):
        merged = merge_ranked(
            "python docs",
            [
                ("parallel", [hit("https://docs.python.org/3/?utm_source=x", "Python docs")]),
                ("exa", [hit("https://docs.python.org/3/", "Python documentation", "Official docs")]),
            ],
            5,
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["providers"], ["parallel", "exa"])

    def test_extract_falls_back_per_url(self):
        good = "A" * 300
        primary = FakeProvider("tavily", extract_rows=[
            {"url": "https://ok.example", "title": "OK", "content": good, "error": None},
            {"url": "https://bad.example", "title": "", "content": "", "error": "blocked"},
        ])
        fallback = AsyncFakeProvider("keenable", extract_rows=[
            {"url": "https://bad.example", "title": "Recovered", "content": "B" * 300, "error": None},
        ])
        router = self.make_router(FakeProvider("search"), extract_primary=primary, fallbacks=[fallback])
        result = asyncio.run(router.extract(["https://ok.example", "https://bad.example"]))
        self.assertIsNone(result[0].get("error"))
        self.assertIsNone(result[1].get("error"))
        self.assertEqual(result[0]["providers"], ["tavily"])
        self.assertEqual(result[1]["providers"], ["tavily", "keenable"])
        self.assertEqual(fallback.extract_calls, [["https://bad.example"]])

    def test_extract_reports_total_failure(self):
        primary = FakeProvider("tavily", fail=True)
        fallback = FakeProvider("keenable", fail=True)
        router = self.make_router(FakeProvider("search"), extract_primary=primary, fallbacks=[fallback])
        result = asyncio.run(router.extract(["https://bad.example"]))
        self.assertTrue(result[0].get("error"))
        self.assertEqual(result[0]["providers"], ["tavily", "keenable"])

    def test_hard_stop_skips_precision_search(self):
        primary = FakeProvider("parallel", [
            hit("https://one.example/docs", "Official documentation one"),
            hit("https://two.example/docs", "Official documentation two"),
            hit("https://three.example/docs", "Official documentation three"),
        ])
        precision = FakeProvider("tavily", [hit("https://never.called", "Never called")])
        router = KlavaWebRouterCore(
            primary,
            precision,
            FakeProvider("rescue"),
            FakeProvider("extract"),
            [],
            DenyBudget(),
        )
        router.search("official documentation", limit=3)
        self.assertEqual(precision.search_calls, 0)

    def test_hard_stop_skips_precision_extract(self):
        precision = FakeProvider("tavily", extract_rows=[
            {"url": "https://a.example", "content": "precision " * 80},
        ])
        fallback = FakeProvider("keenable", extract_rows=[
            {"url": "https://a.example", "content": "fallback " * 80},
        ])
        router = KlavaWebRouterCore(
            FakeProvider("search"),
            FakeProvider("cross"),
            FakeProvider("rescue"),
            precision,
            [fallback],
            DenyBudget(),
        )
        result = asyncio.run(router.extract(["https://a.example"]))
        self.assertEqual(precision.extract_calls, [])
        self.assertTrue(result[0]["content"].startswith("fallback"))


class SafetyTests(unittest.TestCase):
    def test_site_filter_is_not_fooled_by_userinfo(self):
        fake = "https://docs.python.org:x@evil.example/page"
        self.assertEqual(canonical_url(fake), "")
        merged = merge_ranked("site:docs.python.org slots", [("a", [{"url": fake, "title": "slots"}])], 5)
        self.assertEqual(merged, [])

    def test_hosts_that_browsers_read_differently_are_rejected(self):
        for url in (
            "https://evil.example\\.docs.python.org/page",
            "https://evil.example%2f.docs.python.org/",
            "https://evil.example /.docs.python.org/",
            "https://evil.example\uff0f.docs.python.org/",
            "https://[not-an-ip]/",
            "https://[2001:db8::1%.docs.python.org]/",
            "http://[::1]:80/x",
        ):
            self.assertEqual(canonical_url(url), "", url)
        self.assertEqual(canonical_url("https://bücher.example/a"), "https://bücher.example/a")

    def test_canonical_url_keeps_port(self):
        self.assertEqual(canonical_url("https://www.Example.com:8443/a/"), "https://example.com:8443/a")
        self.assertEqual(canonical_url("https://example.com:bad/x"), "")

    def test_lost_race_for_last_credit_skips_paid_provider(self):
        class RacingBudget:
            def can_spend(self, credits):
                return True

            def spend(self, credits):
                raise RuntimeError("someone else took the last credit")

        paid = FakeProvider("tavily", [{"url": "https://x.example/1", "title": "t"}])
        router = KlavaWebRouterCore(
            search_primary=FakeProvider("parallel"), search_crosscheck=paid, search_rescue=FakeProvider("keenable"),
            extract_primary=paid, extract_fallbacks=[], precision_budget=RacingBudget(),
        )
        self.assertFalse(router.search("anything", limit=5)["success"])
        asyncio.run(router.extract(["https://x.example/1"]))
        self.assertEqual((paid.search_calls, paid.extract_calls), (0, []))


if __name__ == "__main__":
    unittest.main()


def test_served_by_failover_is_visible_in_diagnostics():
    class ServedBy(FakeProvider):
        def search(self, query, limit=5):
            out = super().search(query, limit)
            out["data"]["served_by"] = "exa"
            return out

    hits = [{"url": f"https://ex{i}.com/qwen", "title": f"Qwen 4 model {i}", "description": "Qwen 4 model release"} for i in range(5)]
    primary = ServedBy("parallel", search_hits=hits)
    router = KlavaWebRouterCore(primary, FakeProvider("tavily"), FakeProvider("keenable"), FakeProvider("tavily"), [], DenyBudget())
    diag = router.search("Qwen 4 model release", limit=5)["data"]["router"]
    assert diag["providers"][0] == "parallel>exa"
    assert diag["raw_counts"]["parallel>exa"] == 5


def test_merge_ranked_caps_long_descriptions():
    from router_core import MAX_DESCRIPTION_CHARS, merge_ranked
    long = "word " * 2000
    hits = merge_ranked("word", [("p", [{"url": "https://a.example/x", "title": "t", "description": long},
                                         {"url": "https://b.example/y", "title": "t2", "description": "short"}])], 5)
    by_url = {h["url"]: h["description"] for h in hits}
    assert len(by_url["https://a.example/x"]) <= MAX_DESCRIPTION_CHARS + 2
    assert by_url["https://a.example/x"].endswith("…")
    assert by_url["https://b.example/y"] == "short"
