# X collection results

This document reports the first full collection, as produced by
`src/collect_x.py` and `src/build_x_tables.py`.

## Run

| Field | Value |
| --- | --- |
| Query | `from:<x_user_id> -is:retweet` (retweets excluded) |
| Window | 2022-04-01 to 2026-10-02, in 165 monthly slices |
| Endpoints | full-archive counts and full-archive search, with `referenced_tweets.id` expansions |
| Collected at (UTC) | 2026-10-02 |
| Cost | $72.65 ($1.65 counts, 11,028 post reads, 3,171 referenced-post reads) |
| Raw data | 20 MB in `data/raw/x/<actor_id>/<YYYY-MM>.jsonl` |

## Posts by actor

| Actor ID | Counted | Collected (unique) | Share |
| --- | ---: | ---: | ---: |
| `pedro_sanchez` | 3,903 | 3,902 | 99.97% |
| `alberto_nunez_feijoo` | 3,518 | 3,515 | 99.91% |
| `santiago_abascal` | 3,450 | 3,446 | 99.88% |
| **Total** | **10,871** | **10,863** | **99.93%** |

Their counters, which include retweets, stood at 35,970, 12,871 and 49,715
posts respectively, so most of their activity is retweeting and is not part
of this corpus.

## Posts by type

| Type | Posts |
| --- | ---: |
| Original | 7,625 |
| Quote | 2,532 |
| Reply | 706 |

3,032 referenced posts (the quoted or replied-to post) were stored with their
text. 36 references have no stored text, usually because the referenced post
is no longer available.

## Quality control

* 158 of the 165 monthly slices collected exactly as many posts as the counts
  endpoint reported.
* Seven slices are one post short, eight posts in total (0.07%): `pedro_sanchez`
  2026-09, `alberto_nunez_feijoo` 2025-08, 2026-08 and 2026-09,
  `santiago_abascal` 2023-10, 2024-05 and 2025-11 (two short). Posts deleted
  between counting and downloading cannot be retrieved, which is the expected
  behaviour and the reason the collection date is recorded.
* The corpus is therefore the set of posts that were still public on
  2026-10-02.

## Two API behaviours worth knowing

* **A `next_token` is returned even on the last page.** Following it returns
  the last post again, which produced one duplicate per monthly slice (165 in
  total) in this run. They are removed when the tables are built, and the
  collector now stops as soon as a page adds no new post, so later runs do not
  pay for them.
* **Post text can contain U+2028**, the Unicode line separator. Python's
  `str.splitlines()` treats it as a line break, which split stored JSON pages
  in two and silently dropped 236 posts from the first build. The readers now
  split on newlines only. The stored data was never affected.

## Extension to 6 December 2026

The corpus was extended through the campaign and the week after the general
election of 29 November 2026, with the same query and fields as the first run.

| Field | Value |
| --- | --- |
| Window | 2026-10-02T10:38:57Z (where the first run stopped) to 2026-12-07T00:00:00Z |
| Command | `python src/collect_x.py --end 2026-12-07 --skip-counts --yes`, after a separate `--counts-only` run the same morning |
| Collected at (UTC) | 2026-12-07 |
| Cost | about $5.12 ($0.09 counts, 884 post reads, 122 referenced-post reads) |
| Raw data | October in `<actor_id>/2026-10_from-20261002T103857Z.jsonl`, November and December in `<YYYY-MM>.jsonl` |

| Actor ID | Counted | Collected | Original | Quote | Reply |
| --- | ---: | ---: | ---: | ---: | ---: |
| `pedro_sanchez` | 335 | 332 | 308 | 24 | 0 |
| `alberto_nunez_feijoo` | 228 | 222 | 199 | 23 | 0 |
| `santiago_abascal` | 333 | 330 | 250 | 75 | 5 |
| **Total** | **896** | **884** | **757** | **122** | **5** |

November, the campaign month, holds 490 of the 757 original posts (Sánchez
216, Feijóo 119, Abascal 155). In the six days of December there are 11.
Abascal posted a much larger share of original posts than before (76%,
against 38% over the first window).

Twelve counted posts (1.3%) were not returned: one in each October slice, two
in the November slices of Sánchez and Abascal, and five in Feijóo's November.
Every slice ended with an empty page and no `next_token`, so pagination was
complete. These are posts the counts endpoint still includes but search no
longer returns, most likely deleted. The posts of the extension are those still public on
2026-12-07.

With the extension the corpus has 11,747 posts (Sánchez 4,234, Feijóo 3,737,
Abascal 3,776; 8,382 original, 2,654 quote, 711 reply), from 2022-04-01 to
2026-12-06. The tables in `data/processed/` were not rebuilt: `x_stimuli.csv`
and the files derived from it still hold the first corpus, which the persona
experiments used. The extended corpus went through the same steps
(`build_x_tables.py`, `assign_x_topics.py`, `prepare_x_stimuli.py`,
`sample_x_stimuli.py`) into `data/processed/x_extended_20261206/`. Every post
of the first window keeps the same topic, exclusion reasons, anonymized text
and selection there, and the topics kept by the coverage check are the same
four (health still has only 4 Abascal posts).

Of the 757 new original posts, 672 pass every check and 106 are on the four
topics, so the stimuli grow from 1,075 to 1,181:

| New stimuli | Sánchez | Feijóo | Abascal | Total |
| --- | ---: | ---: | ---: | ---: |
| economy_employment | 20 | 3 | 0 | 23 |
| household_costs | 35 | 11 | 3 | 49 |
| immigration_border | 4 | 6 | 6 | 16 |
| corruption | 1 | 9 | 8 | 18 |
| **Total** | **60** | **29** | **17** | **106** |
| of which pre-campaign, 2 Oct to 12 Nov | 27 | 19 | 15 | 61 |
| of which campaign, 13 to 27 Nov | 32 | 10 | 2 | 44 |
| of which election day and after, 29 Nov to 6 Dec | 1 | 0 | 0 | 1 |

Periods use Madrid dates. The campaign runs the 15 days that end the day
before the reflection day (28 November).

The API behaved differently from the first run in one respect: the page after
the last one came back empty instead of repeating the last post. The
collector stops on either.
