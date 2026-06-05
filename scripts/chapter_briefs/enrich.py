#!/usr/bin/env python3
"""
enrich.py — generate a tight 60-80 word executive brief for every surah,
written from the surah's own theme structure plus chapter metadata.

For each of the 114 surahs we send the LLM:
  - name (simple, Arabic, complex transliteration)
  - revelation place + order, ayah count
  - the ordered list of theme_short titles already in the DB

The LLM returns a brief that reads as a single paragraph orienting the
reader: what this surah covers, its narrative arc or doctrinal thrust,
its emotional register. NOT a tafsir — just the lift the reader needs
to walk into the surah with context.

Adds a `brief` column to the `chapters` table (idempotent — `ALTER
ADD COLUMN` only fires if absent). UPDATE per row when the LLM
returns. ~$1.20 total. ~10 minutes wall time at 4 workers.
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import os
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Sequence

import httpx


DEFAULT_API_BASE = "https://router.darra.ai/v1"
DEFAULT_MODEL = "cc/claude-opus-4-7"
DEFAULT_WORKERS = 4
DEFAULT_RATE_LIMIT_MS = 250
DEFAULT_TIMEOUT_S = 180
MAX_RETRIES = 5

HERE = Path(__file__).resolve().parent
TARGET_DB = HERE.parent.parent / "ayyat" / "Resources" / "Data" / "quran.db"
BACKUP = TARGET_DB.with_suffix(".db.pre-briefs-backup")

LOG = logging.getLogger("briefs")


# ─── Data types ─────────────────────────────────────────────────────────────


@dataclasses.dataclass(frozen=True)
class ChapterJob:
    chapter_id: int
    name_simple: str
    name_arabic: str
    name_complex: str
    verses_count: int
    revelation_place: str
    revelation_order: int
    bismillah_pre: int
    theme_shorts: tuple[str, ...]


# ─── Database I/O ───────────────────────────────────────────────────────────


def ensure_brief_column(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(chapters)")}
    if "brief" not in existing:
        conn.execute("ALTER TABLE chapters ADD COLUMN brief TEXT")
        conn.commit()


def load_jobs(conn: sqlite3.Connection, only_missing: bool) -> list[ChapterJob]:
    where = "WHERE brief IS NULL OR brief = ''" if only_missing else ""
    rows = conn.execute(f"""
        SELECT id, name_simple, name_arabic, name_complex,
               verses_count, revelation_place, revelation_order,
               bismillah_pre
        FROM chapters
        {where}
        ORDER BY id
    """).fetchall()

    jobs: list[ChapterJob] = []
    for r in rows:
        cid = r[0]
        theme_shorts = tuple(
            row[0]
            for row in conn.execute(
                "SELECT theme_short FROM themes WHERE surah_number = ? ORDER BY ayah_from",
                (cid,),
            ).fetchall()
            if row[0]
        )
        jobs.append(ChapterJob(
            chapter_id=cid,
            name_simple=r[1] or "",
            name_arabic=r[2] or "",
            name_complex=r[3] or "",
            verses_count=r[4] or 0,
            revelation_place=r[5] or "",
            revelation_order=r[6] or 0,
            bismillah_pre=r[7] or 0,
            theme_shorts=theme_shorts,
        ))
    return jobs


def write_brief(conn: sqlite3.Connection, chapter_id: int, brief: str) -> None:
    conn.execute(
        "UPDATE chapters SET brief = ? WHERE id = ?",
        (brief, chapter_id),
    )
    conn.commit()


# ─── LLM prompt + parsing ───────────────────────────────────────────────────


SYSTEM_PROMPT = """\
You write tight, evocative executive briefs for each surah of the Quran. The brief sits in a mobile Quran app, visible the moment a user opens a surah, before they read any ayah. Its job is to give them just enough orientation that they can step into the text knowing what it's about.

INPUT: a JSON object with the surah's metadata and an ordered list of its theme_short titles (the section-heading distillation of every passage in the surah).

OUTPUT: a JSON object {"b": "<brief>"} where `b` is the brief itself.

CONSTRAINTS:

1. Length: 50 to 90 words. Aim for 65-75. One paragraph. No bullets.
2. Voice: gentle, literate, reverent. The reader is curious and worthy of being addressed thoughtfully — not condescending, not academic, not preachy.
3. Content: tell the reader what THIS SURAH IS ABOUT — its narrative arc if it's a story surah, its doctrinal thrust if it's discursive, its emotional register if it's praise or supplication. Use the theme_shorts as your raw material; you have the structure of the surah in your input.
4. Do NOT recite the section list back. Distill it into prose.
5. Do NOT include the surah's name, revelation place, ayah count, or revelation order in the brief — those are shown around it in the UI.
6. Do NOT say "this surah is" or "this chapter is" repeatedly. Vary openings: "Tells the story of…", "A meditation on…", "Opens with…", "Two themes braid here…", etc.
7. Honour Saheeh International conventions: macrons on names ("Yūsuf", "Mūsā", "Ibrāhīm", "Allāh"). Salutations like ﷺ after Prophet's name when relevant.
8. Return ONLY valid JSON, one object. No markdown, no commentary.

EXAMPLES (study the register):

Input:
{"name_simple":"Yusuf","name_complex":"Yūsuf","verses_count":111,"revelation_place":"makkah","theme_shorts":["Quran revealed in Arabic","The story of Yusuf begins","Lessons for those who seek","Yusuf thrown in the well","The lie of the wolf","Yusuf sold into Egypt","A kind master in Egypt","Yusuf resists seduction","The banquet and imprisonment","Yusuf interprets prisoners' dreams","..."]}

Output:
{"b":"Tells the story of Prophet Yūsuf from his childhood dream to his rise as Egypt's steward — betrayed by brothers, sold into slavery, tested by temptation in 'Azīz's house, imprisoned, then elevated through dream interpretation, and finally reunited with the family that wronged him. A parable of patience: Allāh's plan unfolds slowly, and a believer's trust through suffering is itself the path to vindication."}

Input:
{"name_simple":"Al-Falaq","name_complex":"Al-Falaq","verses_count":5,"revelation_place":"makkah","theme_shorts":["Seek refuge from evil"]}

Output:
{"b":"A prayer of refuge from harm — the darkness of night, the envy of envious souls, the whispered evil of those who blow knots in magic. One of the two protective surahs (al-mu'awwidhatayn) the Prophet ﷺ recited for himself and his household, traditionally paired with An-Nās as the final shelter at the close of the day."}

Now produce the JSON for the input below.
"""


def build_user_prompt(job: ChapterJob) -> str:
    return json.dumps({
        "name_simple": job.name_simple,
        "name_complex": job.name_complex,
        "verses_count": job.verses_count,
        "revelation_place": job.revelation_place,
        "theme_shorts": list(job.theme_shorts),
    }, ensure_ascii=False)


def _extract_json_object(text: str) -> str:
    start = text.find("{")
    if start == -1:
        raise ValueError("No JSON object in response")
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
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise ValueError("Unbalanced JSON object")


def parse_brief(content: str) -> str:
    content = content.strip()
    if content.startswith("```"):
        content = content.strip("`").lstrip("json").strip()
    obj = json.loads(_extract_json_object(content))
    if not isinstance(obj, dict):
        raise ValueError("Response is not a JSON object")
    brief = str(obj.get("b") or "").strip()
    if not brief:
        raise ValueError("Empty brief in response")
    return brief


# ─── LLM client ─────────────────────────────────────────────────────────────


class LLMClient:
    def __init__(self, api_key: str, api_base: str, model: str,
                 timeout_s: int, rate_limit_ms: int) -> None:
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
                    "max_tokens": 1024,
                }
                if "opus-4-7" not in self.model:
                    body["temperature"] = 0.3
                resp = await self.client.post(
                    f"{self.api_base}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json=body,
                )
                if resp.status_code == 429:
                    await asyncio.sleep(2 ** attempt)
                    continue
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"]
            except Exception as e:
                last_err = e
                LOG.warning("attempt %d/%d failed: %s", attempt + 1, MAX_RETRIES, e)
                await asyncio.sleep(min(2 ** attempt, 30))
        raise RuntimeError(f"failed after {MAX_RETRIES} attempts") from last_err


# ─── Worker ─────────────────────────────────────────────────────────────────


async def process_chapter(
    client: LLMClient,
    job: ChapterJob,
    conn: sqlite3.Connection,
    db_lock: asyncio.Lock,
    progress: dict,
    dry_run: bool,
) -> str:
    try:
        raw = await client.complete(SYSTEM_PROMPT, build_user_prompt(job))
        brief = parse_brief(raw)
    except Exception as e:
        LOG.error("chapter %d failed: %s", job.chapter_id, e)
        return "error"

    if dry_run:
        LOG.info("%d %s: %s", job.chapter_id, job.name_simple, brief)
    else:
        async with db_lock:
            write_brief(conn, job.chapter_id, brief)

    progress["done"] += 1
    if progress["done"] % 10 == 0 or progress["done"] == progress["total"]:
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
    if not TARGET_DB.exists():
        LOG.error("target db missing: %s", TARGET_DB)
        return 2

    if not BACKUP.exists() and not args.dry_run:
        LOG.info("backing up %s -> %s", TARGET_DB.name, BACKUP.name)
        shutil.copy2(TARGET_DB, BACKUP)

    conn = sqlite3.connect(TARGET_DB, check_same_thread=False)
    try:
        ensure_brief_column(conn)
        jobs = load_jobs(conn, only_missing=not args.retry_all)
        if args.limit and len(jobs) > args.limit:
            jobs = jobs[: args.limit]
        if not jobs:
            LOG.info("all chapters already have briefs")
            return 0

        LOG.info("queued %d chapters | model=%s | workers=%d",
                 len(jobs), args.model, args.workers)

        client = LLMClient(
            api_key=api_key, api_base=args.api_base, model=args.model,
            timeout_s=args.timeout, rate_limit_ms=args.rate_limit_ms,
        )
        db_lock = asyncio.Lock()
        sem = asyncio.Semaphore(args.workers)
        progress = {"done": 0, "total": len(jobs), "start": time.monotonic()}

        async def _worker(j: ChapterJob) -> str:
            async with sem:
                return await process_chapter(client, j, conn, db_lock, progress, args.dry_run)

        tasks = [asyncio.create_task(_worker(j)) for j in jobs]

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
        LOG.info("done. %s", summary)
        return 0 if summary.get("error", 0) == 0 else 1
    finally:
        conn.close()


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Generate per-surah executive briefs.")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--api-base", default=DEFAULT_API_BASE)
    p.add_argument("--api-key", default=None)
    p.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    p.add_argument("--rate-limit-ms", type=int, default=DEFAULT_RATE_LIMIT_MS)
    p.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT_S)
    p.add_argument("--limit", type=int, default=0)
    p.add_argument("--retry-all", action="store_true", help="Re-do every chapter, not just missing.")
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
