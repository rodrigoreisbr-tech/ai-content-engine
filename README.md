# AI Content Engine

**A production LLM pipeline that turns technology news into original, bilingual (Portuguese and English) articles and LinkedIn posts, with quality gates that reject weak content before it is published.**

Running unattended on a schedule since April 2026: **241 articles screened, 62 rejected by the editorial quality gate, 176 published as 352 SEO-ready posts** (one in Portuguese and one in English each), with source attribution in every post.

![python](https://img.shields.io/badge/python-3.11-blue)
![openai](https://img.shields.io/badge/LLM-OpenAI-412991)
![postgres](https://img.shields.io/badge/state-Supabase%20Postgres-3ecf8e)
![wordpress](https://img.shields.io/badge/publish-WordPress%20XML--RPC-21759b)
![tests](https://img.shields.io/badge/tests-pytest-0a9edc)

## The problem

A small business blog needs fresh, relevant content in two languages, but summarizing news adds no value and paying writers for daily posts does not fit the budget. The goal was a system that **adds an original point of view** (what the news means for a mid-size company), **refuses topics that do not fit**, and publishes in both languages **without a human in the loop for routine posts**.

## How it works

```mermaid
flowchart LR
    RSS[9 RSS feeds<br/>PT and EN] --> F[Filter<br/>freshness, excluded terms,<br/>keyword score]
    F --> D{Seen before?<br/>URL hash in Postgres}
    D -- new --> A[LLM call 1<br/>strategic analysis<br/>+ quality verdict]
    A -- rejected --> X[discarded<br/>status saved]
    A -- passes --> G1[LLM call 2<br/>Portuguese package]
    A -- passes --> G2[LLM call 3<br/>English package<br/>rewritten, not translated]
    G1 --> V{Validation<br/>length, source link,<br/>SEO keyword, tags}
    G2 --> V
    V -- ok --> P[WordPress<br/>XML-RPC + Polylang<br/>+ Rank Math SEO]
    V -- fails --> R[review_required]
    P --> S[(Supabase Postgres<br/>history, content,<br/>post ids and URLs)]
```

1. **Collect** articles from 9 technology feeds (VentureBeat AI, MIT Technology Review, The Verge, Ars Technica, OpenAI, Hugging Face, Exame, Tecnoblog, Olhar Digital), keeping only the last 48 hours.
2. **Filter** by excluded title terms (gadget deals, games, reviews) and a weighted keyword score per editorial topic.
3. **Deduplicate** by URL hash in Postgres, so the same story is never paid for twice.
4. **Analyze** (LLM call 1): the prompt asks for what is *implicit*, who wins and loses, and a concrete action for a 50 to 500 employee company. The model also returns a quality verdict; promotional, vague or off-topic items are **rejected here, before the expensive generation calls**.
5. **Generate** (LLM calls 2 and 3): one package per language with a LinkedIn post, an HTML article of about 1,000 words, title, slug, meta description, focus keyword and tags. The English version is written for an English reader, not translated.
6. **Validate** in code: minimum length, the source URL present in the article, the focus keyword in title, body and meta description, a title of 60 characters or less, 3 to 5 tags from an approved taxonomy. Anything that fails goes to `review_required` instead of the site.
7. **Publish** to WordPress over XML-RPC, link the two languages through a small Polylang REST bridge (`wp-mu-plugin/`), write Rank Math SEO fields, upload the source image or generate a unique editorial cover.
8. **Record** every state transition in Postgres (`raw`, `processed`, `discarded`, `review_required`, `failed`) with WordPress post ids and URLs.

## Results in production

| Metric | Value |
| --- | --- |
| Running since | April 12, 2026 (systemd timer, twice a week) |
| Articles that passed the keyword filter | 241 |
| Rejected by the LLM editorial gate | 62 (26%) |
| Published, bilingual | 176 articles, 352 posts |
| Hard failures | 2 |
| Sources that produced published posts | 7 of 9 |

## Design decisions

- **Reject early, pay late.** The cheap analysis call decides if an article deserves the two expensive generation calls. A quarter of the candidates stop there.
- **Validation is code, not a prompt.** The model is asked to follow the rules, and Python checks them. A post without the source link never reaches the site.
- **Idempotent by design.** URL hashes and status columns in Postgres make reruns safe after a crash or a partial publish.
- **Two languages, two generations.** Rewriting per language reads better than machine translation and lets each version target its own SEO keyword.
- **No local state in production.** History lives in Supabase, media in WordPress, temporary images are deleted right after upload. The server keeps nothing worth backing up.
- **Lean operations.** A systemd service and timer (`deploy/`), secrets in a root-owned env file, no open ports, logs in `journalctl`.

## Project layout

| Path | What it is |
| --- | --- |
| `main.py` | CLI and orchestration: `--dry-run`, `--mode draft`, `--mode review`, `--status` |
| `src/collectors/rss_collector.py` | Feed collection with timeouts and freshness window |
| `src/processors/filter.py` | Excluded terms, keyword scoring, editorial topic classification |
| `src/generators/content_generator.py` | The three LLM calls and the validation rules |
| `src/clients/ai_client.py` | OpenAI client with JSON parsing and error handling |
| `src/publishers/wordpress_publisher.py` | XML-RPC publishing, categories, tags, media, Polylang linking, Rank Math fields |
| `src/utils/database.py` | Postgres state and history |
| `src/utils/image_handler.py` | Source image download (with private-address checks) or generated cover |
| `prompts/` | The analysis and generation prompts, versioned with the code |
| `supabase/schema.sql` | Database schema |
| `wp-mu-plugin/` | WordPress must-use plugin that exposes Polylang language linking over REST |
| `deploy/` | systemd service, timer and deployment notes |
| `tests/` | Pytest suite for the database layer, images and publishing |

## Run it

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env           # OPENAI_API_KEY, DATABASE_URL, WordPress credentials
psql "$DATABASE_URL" -f supabase/schema.sql

python main.py --dry-run --limit 5     # collect and filter only, no LLM calls
python main.py --mode draft --limit 3  # generate and store, do not publish
python main.py --limit 3               # generate and publish to WordPress
python main.py --status                # last processed articles
pytest -q
```

Feeds, keywords, topics, models, quality thresholds and WordPress defaults are all in [`config.yaml`](config.yaml). The cover brand text comes from the `COVER_BRAND` environment variable.

## What I would add next

- Token and cost logging per run (the next item on the list).
- An LLM-as-a-judge sample review of published posts, tracked over time.
- A second, cheaper model for the analysis gate, compared against the current one on the same articles.

---

Built by [Rodrigo Reis](https://www.linkedin.com/in/rodrigoreisbr/). Licensed under MIT. · More projects and case studies at [godatablue.com](https://www.godatablue.com/en/projects/)
