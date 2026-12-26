# hermes-free-web-search

Free web search for [Hermes Agent](https://github.com/NousResearch/hermes-agent) that checks its own results. No API keys needed.

I run a personal AI agent called Klava. Search is what she uses most, and free search APIs kept failing her in a quiet way: the call says `success`, but the results are junk. So before the agent sees anything, this plugin looks at the results, and if they look weak, it asks a second, independent index.

## Numbers from daily use

452 searches by a live agent, 23 September to 26 December 2026:

| | |
| --- | --- |
| Passed the quality check in the end | 434 (96%) |
| Needed only one free index | 248 (55%) |
| Were checked against a second index | 204 (45%) |
| Reached for Tavily, the only provider with a key | 9 (2%) |

"Passed" means passed this plugin's own check, not that a person rated every answer. These are the searches still in the agent's log, not everything it ever searched.

## How it works

1. **Ask one free index** (Parallel).
2. **Check the results.** Are there enough of them? Do at least two of the top three match the query? If you asked for `site:`, is every result really from that site?
3. **Ask a second free index** (Keenable) if the check failed, or if the query needs a reliable source: official docs, prices, laws, exact quotes. The two result lists are merged, and pages found by both move up.
4. **Tavily is the last resort**, and only if you gave it a key. A local counter stops at 900 of the 1,000 free monthly credits, so you never slide into paid usage.

Reading pages works the same way, one URL at a time, so one broken page does not ruin the batch.

Every answer says which providers were used and what the check did not like:

```json
"router": {
  "providers": ["parallel", "keenable"],
  "cross_checked": true,
  "quality_reasons": []
}
```

It works in English and Russian: words are compared by their first letters, so Russian endings don't break the match.

## Install

```bash
hermes plugins install jaksoncompany888-stack/hermes-free-web-search
```

Then in `~/.hermes/config.yaml`:

```yaml
web:
  search_backend: klava-router-v2
  extract_backend: klava-router-v2
```

Restart Hermes.

**Optional, Tavily:** set `TAVILY_API_KEY`, or put it into `~/.hermes/credentials/tavily.env`. To change where the counter stops, set `KLAVA_TAVILY_HARD_STOP`.

Tested with Hermes 0.23.3. It uses Hermes' own search providers, so a big Hermes update can break it.

## Limits

- Free indexes have their own rate limits and can be slow. Usually a search takes 1 to 3 seconds, sometimes 15.
- The counter only sees Tavily calls made by this plugin.
- A good match is not a proof. For facts that matter, the agent should still open the page.
- The list of "official" sites is short: Python, Telegram, OpenAI, Hermes and the Bank of Russia. Add yours in `_AUTHORITY_HINTS`.

## Tests

```bash
PYTHONPATH=. python -m unittest discover -s tests
```

Two tests need the Hermes source on `PYTHONPATH` and are skipped without it.

## Who made it

The idea, the requirements and the daily testing are mine. The code was written by AI agents, Klava and Claude, and checked against live searches.

MIT license.
