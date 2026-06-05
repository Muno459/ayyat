#!/usr/bin/env python3
"""
enrich.py — turn QUL's vetted tafsir-derived theme headings into a
shipped `themes` table on ayyat's bundled quran.db.

The QUL source (`ayah-themes.db`) has 2,098 rows (each theme duplicated
2x in the source) covering 1,049 unique theme ranges. Each row is a
narrative summary spanning ~6 ayahs. The summaries are great for the
study-sheet "About this passage" context (full version) but too long
for inline reader section dividers (avg 82 chars, max 302).

This script:

  1. Dedupes the QUL source.
  2. Calls an LLM (Opus 4.7 over router.darra.ai) per batch of ~20
     themes, generating:
       - `theme_short`: 3-8 word punchy section heading (used as
         reader section divider + TOC row title)
       - `tags`: 3-5 lowercase topical tags (used for cross-Quran
         "Browse by topic" search)
  3. Writes everything into a new `themes` table on quran.db:
        (id, surah_number, ayah_from, ayah_to,
         theme_full, theme_short, tags, model_version)

`tags` is stored as a JSON array string for SQLite LIKE-based filtering;
SQLite's native JSON1 support also works for `json_each` over it.

We DO NOT touch the `theme_full` text from QUL — it's vetted content.
The LLM only ADDS layers (short heading, tags), never rewrites.

Cost: ~$1.50 total. Wall time: ~10 minutes with 4 workers.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import re
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import httpx


# ─── Configuration ──────────────────────────────────────────────────────────

DEFAULT_API_BASE = "https://router.darra.ai/v1"
DEFAULT_MODEL = "cc/claude-opus-4-7"
DEFAULT_BATCH_SIZE = 20
DEFAULT_WORKERS = 4
DEFAULT_RATE_LIMIT_MS = 250
DEFAULT_TIMEOUT_S = 180
MAX_RETRIES = 5

HERE = Path(__file__).resolve().parent
SOURCE_DB = HERE / "ayah-themes.db"
TARGET_DB = HERE.parent.parent / "ayyat" / "Resources" / "Data" / "quran.db"
BACKUP = TARGET_DB.with_suffix(".db.pre-themes-backup")

LOG = logging.getLogger("themes_enrich")


# ─── Data types ─────────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class ThemeJob:
    """A unique theme range awaiting LLM enrichment."""
    job_id: int           # row id we'll write back to
    surah: int
    ayah_from: int
    ayah_to: int
    theme_full: str


@dataclasses.dataclass
class Enriched:
    job_id: int
    theme_short: str
    tags: list[str]


# ─── Database I/O ───────────────────────────────────────────────────────────


SCHEMA = """
CREATE TABLE IF NOT EXISTS themes (
    id            INTEGER PRIMARY KEY,
    surah_number  INTEGER NOT NULL,
    ayah_from     INTEGER NOT NULL,
    ayah_to       INTEGER NOT NULL,
    theme_full    TEXT    NOT NULL,
    theme_short   TEXT,                    -- populated by LLM
    tags          TEXT,                    -- JSON array, populated by LLM
    model_version TEXT,
    UNIQUE (surah_number, ayah_from, ayah_to, theme_full)
);
CREATE INDEX IF NOT EXISTS idx_themes_lookup ON themes (surah_number, ayah_from);
"""


def load_source_themes(source_path: Path) -> list[tuple[int, int, int, str]]:
    """Read + dedupe the QUL ayah-themes.db source."""
    src = sqlite3.connect(source_path)
    try:
        rows = src.execute("""
            SELECT DISTINCT surah_number, ayah_from, ayah_to, theme
            FROM themes
            WHERE theme IS NOT NULL AND theme != ''
            ORDER BY surah_number, ayah_from, ayah_to
        """).fetchall()
        return rows
    finally:
        src.close()


def install_themes(target: sqlite3.Connection, source_rows: list) -> dict[int, ThemeJob]:
    """Insert the deduped QUL data with empty short/tags. Returns the
    set of jobs that still need LLM enrichment (theme_short is NULL)."""
    target.executescript(SCHEMA)
    target.executemany(
        """
        INSERT OR IGNORE INTO themes
            (surah_number, ayah_from, ayah_to, theme_full)
        VALUES (?, ?, ?, ?)
        """,
        source_rows,
    )
    target.commit()

    jobs: dict[int, ThemeJob] = {}
    for r in target.execute("""
        SELECT id, surah_number, ayah_from, ayah_to, theme_full
        FROM themes
        WHERE theme_short IS NULL OR theme_short = ''
        ORDER BY id
    """).fetchall():
        jobs[r[0]] = ThemeJob(
            job_id=r[0],
            surah=r[1],
            ayah_from=r[2],
            ayah_to=r[3],
            theme_full=r[4],
        )
    return jobs


def write_enriched(
    target: sqlite3.Connection,
    rows: Sequence[Enriched],
    model_version: str,
) -> None:
    target.executemany(
        """
        UPDATE themes
        SET theme_short = ?, tags = ?, model_version = ?
        WHERE id = ?
        """,
        [
            (r.theme_short, json.dumps(r.tags, ensure_ascii=False), model_version, r.job_id)
            for r in rows
        ],
    )
    target.commit()


# ─── LLM prompt + parsing ───────────────────────────────────────────────────


SYSTEM_PROMPT = """\
You enrich vetted tafsir-derived theme headings from the Quran. For each input theme — a narrative summary describing what a passage of ayahs is about — you generate:

1. A SHORT section heading (3 to 8 words). This becomes the inline section divider in a Quran reader app, so it must be:
   - Punchy and concrete (a chapter-heading, not a sentence)
   - Preserve the core meaning of the full theme
   - Use proper noun capitalisation (Allāh, Yusuf, Musa, Quran) where Saheeh would
   - No trailing period

2. 3 to 5 topical TAGS for cross-Quran search. Tags must be:
   - lowercase
   - single words or short hyphenated phrases (no spaces)
   - Specific concepts, NOT generic ("yusuf" good, "story" bad)
   - Never just "allah" alone — that matches everything. Use specific Allah-attributes: "allah-mercy", "allah-power", "tawhid"
   - Prefer person names ("yusuf", "musa"), places ("egypt"), concepts ("patience", "hypocrisy"), events ("badr", "judgment-day"), themes ("paradise", "hellfire", "tawhid")

INPUT: JSON array of strings (themes).
OUTPUT: JSON array of objects, one per input theme, in the SAME order:
   {"s": "<short heading>", "t": ["tag1", "tag2", "tag3"]}

Return ONLY the JSON array. No prose, no markdown fences, no commentary.

EXAMPLES:

Input:
["Stepbrothers of Yusuf asked their father to send him with them on a hunting trip and threw him in a dark well",
 "Allah's demand to worship Him",
 "Reward for the believers",
 "Seek refuge with Allah from all evils",
 "Story of king Zul-Qarnain"]

Output:
[
 {"s":"Yusuf thrown in the well","t":["yusuf","family","betrayal","prophets"]},
 {"s":"Call to worship Allah alone","t":["tawhid","worship","obedience"]},
 {"s":"Reward for the believers","t":["believers","paradise","reward"]},
 {"s":"Seek refuge from evil","t":["protection","evil","refuge","supplication"]},
 {"s":"Story of Dhul-Qarnayn","t":["dhul-qarnayn","kingship","gog-magog","travel"]}
]

Now produce the JSON array for the input below.
"""


def build_user_prompt(batch: list[ThemeJob]) -> str:
    arr = [job.theme_full for job in batch]
    return json.dumps(arr, ensure_ascii=False)


def _extract_json_array(text: str) -> str:
    """First balanced [...] block in `text`."""
    start = text.find("[")
    if start == -1:
        raise ValueError("No JSON array in response")
    in_string = False
    escape = False
    depth = 0
    for i in range(start, len(text)):
        ch = text[i]
        if escape:
            escape = False
            continue
        if in_string:
            if ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise ValueError("Unbalanced JSON array")


def parse_llm_response(content: str, batch: list[ThemeJob]) -> list[Enriched]:
    content = content.strip()
    if content.startswith("```"):
        content = content.strip("`").lstrip("json").strip()
    arr = json.loads(_extract_json_array(content))
    if not isinstance(arr, list):
        raise ValueError("Top-level JSON is not an array")
    if len(arr) != len(batch):
        raise ValueError(f"entry count {len(arr)} != input batch size {len(batch)}")

    out: list[Enriched] = []
    for item, job in zip(arr, batch):
        if not isinstance(item, dict):
            raise ValueError(f"Entry not an object: {item!r}")
        short = str(item.get("s") or "").strip()
        tags_raw = item.get("t") or []
        if not isinstance(tags_raw, list):
            tags_raw = []
        tags = [str(t).strip().lower() for t in tags_raw if str(t).strip()]
        if not short:
            # Defensive: fall back to first ~7 words of theme_full
            short = " ".join(job.theme_full.split()[:7]).rstrip(",.;:")
        if not tags:
            tags = ["unspecified"]
        out.append(Enriched(job_id=job.job_id, theme_short=short, tags=tags))
    return out


# ─── LLM client ─────────────────────────────────────────────────────────────


class LLMClient:
    def __init__(
        self,
        api_key: str,
        api_base: str,
        model: str,
        timeout_s: int,
        rate_limit_ms: int,
    ) -> None:
        self.api_key = api_key
        self.api_base = api_base.rstrip("/")
        self.model = model
        self.rate_limit_s = rate_limit_ms / 1000
        self._last_call_at = 0.0
        self._lock = asyncio.Lock()
        self.client = httpx.AsyncClient(timeout=timeout_s, http2=True)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def complete(self, system: str, user: str) -> str:
        async with self._lock:
            wait = self.rate_limit_s - (time.monotonic() - self._last_call_at)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call_at = time.monotonic()

        last_err: Exception | None = None
        for attempt in range(MAX_RETRIES):
            try:
                body: dict[str, Any] = {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "stream": False,
                    "max_tokens": 8192,
                }
                if "opus-4-7" not in self.model:
                    body["temperature"] = 0.0
                resp = await self.client.post(
                    f"{self.api_base}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
                if resp.status_code == 429:
                    backoff = 2 ** attempt
                    LOG.warning("rate-limited, sleeping %ds", backoff)
                    await asyncio.sleep(backoff)
                    continue
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
            except Exception as e:
                last_err = e
                backoff = min(2 ** attempt, 30)
                LOG.warning("request failed (attempt %d/%d): %s; retrying in %ds",
                            attempt + 1, MAX_RETRIES, e, backoff)
                await asyncio.sleep(backoff)
        raise RuntimeError(f"LLM call failed after {MAX_RETRIES} attempts") from last_err


# ─── Worker ─────────────────────────────────────────────────────────────────


async def process_batch(
    client: LLMClient,
    batch: list[ThemeJob],
    target: sqlite3.Connection,
    db_lock: asyncio.Lock,
    progress: dict,
    dry_run: bool,
) -> str:
    try:
        raw = await client.complete(SYSTEM_PROMPT, build_user_prompt(batch))
        enriched = parse_llm_response(raw, batch)
    except Exception as e:
        LOG.error("batch starting at job_id=%d failed: %s", batch[0].job_id, e)
        return "error"

    if dry_run:
        for job, e in zip(batch, enriched):
            LOG.info("  %d:%d-%d  →  %s  %s",
                     job.surah, job.ayah_from, job.ayah_to,
                     e.theme_short, e.tags)
    else:
        async with db_lock:
            write_enriched(target, enriched, client.model)

    progress["done"] += len(batch)
    if progress["done"] % 100 < len(batch) or progress["done"] == progress["total"]:
        elapsed = time.monotonic() - progress["start"]
        rate = progress["done"] / max(elapsed, 0.01)
        eta = (progress["total"] - progress["done"]) / max(rate, 0.01)
        LOG.info("progress: %d/%d (%.2f/s, eta %dm%ds)",
                 progress["done"], progress["total"], rate,
                 int(eta // 60), int(eta % 60))
    return "ok"


# ─── Orchestrator ───────────────────────────────────────────────────────────


async def run(args: argparse.Namespace) -> int:
    api_key = args.api_key or os.environ.get("DARRA_API_KEY") or ""
    if not api_key:
        LOG.error("no API key (use --api-key or set DARRA_API_KEY)")
        return 2
    if not SOURCE_DB.exists():
        LOG.error("source db missing: %s", SOURCE_DB)
        return 2
    if not TARGET_DB.exists():
        LOG.error("target db missing: %s", TARGET_DB)
        return 2

    # Backup the target DB once.
    if not BACKUP.exists() and not args.dry_run:
        LOG.info("backing up %s -> %s", TARGET_DB.name, BACKUP.name)
        shutil.copy2(TARGET_DB, BACKUP)

    source_rows = load_source_themes(SOURCE_DB)
    LOG.info("source has %d unique theme rows", len(source_rows))

    target = sqlite3.connect(TARGET_DB, check_same_thread=False)
    try:
        all_jobs = install_themes(target, source_rows)
        if args.limit and len(all_jobs) > args.limit:
            kept = dict(list(all_jobs.items())[: args.limit])
            all_jobs = kept

        jobs_list = list(all_jobs.values())
        if not jobs_list:
            LOG.info("all themes already enriched — nothing to do")
            return 0

        LOG.info(
            "queued %d themes for enrichment | model=%s | batch=%d | workers=%d",
            len(jobs_list), args.model, args.batch_size, args.workers,
        )

        # Slice into batches.
        batches = [
            jobs_list[i : i + args.batch_size]
            for i in range(0, len(jobs_list), args.batch_size)
        ]

        client = LLMClient(
            api_key=api_key,
            api_base=args.api_base,
            model=args.model,
            timeout_s=args.timeout,
            rate_limit_ms=args.rate_limit_ms,
        )
        db_lock = asyncio.Lock()
        sem = asyncio.Semaphore(args.workers)
        progress = {
            "done": 0,
            "total": len(jobs_list),
            "start": time.monotonic(),
        }

        async def _worker(batch: list[ThemeJob]) -> str:
            async with sem:
                return await process_batch(
                    client, batch, target, db_lock, progress, args.dry_run
                )

        tasks = [asyncio.create_task(_worker(b)) for b in batches]

        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, lambda: [t.cancel() for t in tasks if not t.done()])
            except NotImplementedError:
                pass

        results: list[str] = []
        for fut in asyncio.as_completed(tasks):
            try:
                results.append(await fut)
            except asyncio.CancelledError:
                results.append("cancelled")

        await client.aclose()

        summary = {k: results.count(k) for k in ("ok", "error", "cancelled")}
        LOG.info("done. batches: %s", summary)
        return 0 if summary.get("error", 0) == 0 else 1
    finally:
        target.close()


# ─── CLI ────────────────────────────────────────────────────────────────────


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="LLM-enrich QUL ayah themes into ayyat's quran.db.",
    )
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--api-base", default=DEFAULT_API_BASE)
    p.add_argument("--api-key", default=None, help="Falls back to $DARRA_API_KEY")
    p.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    p.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p.add_argument("--rate-limit-ms", type=int, default=DEFAULT_RATE_LIMIT_MS)
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    p.add_argument("--limit", type=int, default=0, help="Cap themes processed this run.")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
