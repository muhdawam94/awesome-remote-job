#!/usr/bin/env python3
"""Cari lowongan remote, filter, lalu tulis JOBS.md.

Dijalankan otomatis oleh .github/workflows/job-search.yml.
Filter bisa diubah di config/job-search.json.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "config" / "job-search.json"
DATA_DIR = ROOT / "data"
SEEN_FILE = DATA_DIR / "seen_jobs.json"
POOL_FILE = DATA_DIR / "job_pool.json"
LATEST_FILE = DATA_DIR / "latest_jobs.json"
OUTPUT_FILE = ROOT / "JOBS.md"

WIB = timezone(timedelta(hours=7))
USER_AGENT = (
    "Mozilla/5.0 (compatible; awesome-remote-job-search/1.0; "
    "+https://github.com/muhdawam94/awesome-remote-job)"
)

TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"\s+")


def fetch_json(url: str, timeout: int = 35) -> object:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", "replace")
            return json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    raise last_error  # type: ignore[misc]


def fetch_text(url: str, timeout: int = 60) -> str:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
                },
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
            return raw.decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if attempt < 2:
                time.sleep(3 * (attempt + 1))
    raise last_error  # type: ignore[misc]


def http_post_json(url: str, payload: dict, timeout: int = 25) -> int:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.status


def parse_datetime(value: object) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", text):
        try:
            return datetime.fromtimestamp(float(text), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def clean_text(value: object, limit: int = 300) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        value = ", ".join(str(part) for part in value if part)
    text = html.unescape(TAG_RE.sub(" ", str(value)))
    text = SPACE_RE.sub(" ", text).strip()
    return text[:limit].rstrip()


def parse_money(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def fmt_money(value: float, currency: str = "USD", period: str = "year") -> str:
    prefix = "$" if currency.upper() == "USD" else f"{currency.upper()} "
    if value >= 1000:
        amount = f"{value / 1000:.0f}k" if value % 1000 == 0 else f"{value / 1000:.1f}k"
    else:
        amount = f"{value:.0f}"
    suffix = "" if period == "year" else f"/{period}"
    return f"{prefix}{amount}{suffix}"


def salary_range(
    low: object,
    high: object,
    currency: str = "USD",
    period: str = "year",
) -> str:
    low_value = parse_money(low)
    high_value = parse_money(high)
    if period == "year":
        low_value = low_value if low_value and low_value >= 1000 else None
        high_value = high_value if high_value and high_value >= 1000 else None
    if low_value and high_value:
        return (
            f"{fmt_money(low_value, currency, period)}"
            f"-{fmt_money(high_value, currency, period)}"
        )
    if high_value:
        return f"up to {fmt_money(high_value, currency, period)}"
    if low_value:
        return f"{fmt_money(low_value, currency, period)}+"
    return ""


def normalize_salary_min(
    low: object,
    currency: str = "USD",
    period: str = "year",
) -> float | None:
    value = parse_money(low)
    if value is None:
        return None
    if currency.upper() != "USD" or period != "year":
        return None
    return value


def make_job(
    source: str,
    title: object,
    company: object,
    url: object,
    location: object = "",
    posted: datetime | None = None,
    salary: str = "",
    salary_min_usd: float | None = None,
    tags: object = None,
    excerpt: object = "",
) -> dict | None:
    url_text = clean_text(url, 500)
    title_text = clean_text(title, 180)
    if not title_text or not url_text.startswith("http"):
        return None
    company_text = clean_text(company, 140) or "-"
    stable = f"{source}|{company_text.lower()}|{title_text.lower()}"
    job_id = hashlib.sha1(stable.encode("utf-8")).hexdigest()[:16]
    tag_list: list[str] = []
    if isinstance(tags, (list, tuple, set)):
        tag_list = [clean_text(tag, 40) for tag in tags if clean_text(tag, 40)]
    elif tags:
        tag_list = [clean_text(tags, 40)]
    return {
        "id": job_id,
        "title": title_text,
        "company": company_text,
        "url": url_text,
        "source": source,
        "location": clean_text(location, 160) or "Remote",
        "posted": posted.astimezone(timezone.utc).isoformat() if posted else "",
        "salary": clean_text(salary, 100),
        "salary_min_usd": salary_min_usd,
        "tags": tag_list[:15],
        "excerpt": clean_text(excerpt, 280),
    }


def fetch_remotive() -> list[dict]:
    data = fetch_json("https://remotive.com/api/remote-jobs?limit=500")
    items = data.get("jobs", []) if isinstance(data, dict) else []
    jobs: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        job = make_job(
            source="Remotive",
            title=item.get("title"),
            company=item.get("company_name"),
            url=item.get("url"),
            location=item.get("candidate_required_location"),
            posted=parse_datetime(item.get("publication_date")),
            salary=clean_text(item.get("salary"), 100),
            tags=item.get("tags"),
            excerpt=item.get("description"),
        )
        if job:
            jobs.append(job)
    return jobs


def fetch_remoteok() -> list[dict]:
    data = fetch_json("https://remoteok.com/api")
    jobs: list[dict] = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict) or not item.get("position"):
            continue
        job = make_job(
            source="RemoteOK",
            title=item.get("position"),
            company=item.get("company"),
            url=item.get("url") or item.get("apply_url"),
            location=item.get("location"),
            posted=parse_datetime(item.get("date") or item.get("epoch")),
            salary=salary_range(item.get("salary_min"), item.get("salary_max")),
            salary_min_usd=normalize_salary_min(item.get("salary_min")),
            tags=item.get("tags"),
            excerpt=item.get("description"),
        )
        if job:
            jobs.append(job)
    return jobs


def fetch_jobicy() -> list[dict]:
    data = fetch_json("https://jobicy.com/api/v2/remote-jobs?count=100")
    items = data.get("jobs", []) if isinstance(data, dict) else []
    jobs: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        currency = clean_text(item.get("salaryCurrency"), 10) or "USD"
        job = make_job(
            source="Jobicy",
            title=item.get("jobTitle"),
            company=item.get("companyName"),
            url=item.get("url"),
            location=item.get("jobGeo"),
            posted=parse_datetime(item.get("pubDate")),
            salary=salary_range(
                item.get("annualSalaryMin"),
                item.get("annualSalaryMax"),
                currency,
            ),
            salary_min_usd=normalize_salary_min(
                item.get("annualSalaryMin"), currency
            ),
            tags=item.get("jobIndustry"),
            excerpt=item.get("jobExcerpt"),
        )
        if job:
            jobs.append(job)
    return jobs


def fetch_himalayas() -> list[dict]:
    jobs: list[dict] = []
    limit = 20
    for offset in range(0, limit * 10, limit):
        data = fetch_json(
            f"https://himalayas.app/jobs/api?limit={limit}&offset={offset}"
        )
        items = data.get("jobs", []) if isinstance(data, dict) else []
        if not items:
            break
        time.sleep(0.25)
        for item in items:
            if not isinstance(item, dict):
                continue
            currency = clean_text(item.get("currency"), 10) or "USD"
            period = clean_text(item.get("salaryPeriod"), 20) or "year"
            categories = []
            if isinstance(item.get("parentCategories"), list):
                categories.extend(item["parentCategories"])
            if isinstance(item.get("categories"), list):
                categories.extend(item["categories"])
            job = make_job(
                source="Himalayas",
                title=item.get("title"),
                company=item.get("companyName"),
                url=item.get("applicationLink") or item.get("guid"),
                location=item.get("locationRestrictions"),
                posted=parse_datetime(item.get("pubDate")),
                salary=salary_range(
                    item.get("minSalary"),
                    item.get("maxSalary"),
                    currency,
                    period,
                ),
                salary_min_usd=normalize_salary_min(
                    item.get("minSalary"), currency, period
                ),
                tags=categories,
                excerpt=item.get("excerpt"),
            )
            if job:
                jobs.append(job)
        if len(items) < limit:
            break
    return jobs


def fetch_weworkremotely() -> list[dict]:
    root = ET.fromstring(fetch_text("https://weworkremotely.com/remote-jobs.rss"))
    jobs: list[dict] = []
    for item in root.findall("./channel/item"):
        full_title = clean_text(item.findtext("title"), 240)
        if not full_title:
            continue
        if ": " in full_title:
            company, title = full_title.split(": ", 1)
        else:
            company, title = "-", full_title
        skills = clean_text(item.findtext("skills"), 160)
        tags = [
            item.findtext("category") or "",
            item.findtext("type") or "",
        ]
        if skills:
            tags.extend(part.strip() for part in skills.split(","))
        job = make_job(
            source="WeWorkRemotely",
            title=title,
            company=company,
            url=item.findtext("link") or item.findtext("guid"),
            location=item.findtext("region") or "Remote",
            posted=parse_datetime(item.findtext("pubDate")),
            tags=tags,
            excerpt=item.findtext("description"),
        )
        if job:
            jobs.append(job)
    return jobs


FETCHERS = {
    "remotive": fetch_remotive,
    "remoteok": fetch_remoteok,
    "jobicy": fetch_jobicy,
    "himalayas": fetch_himalayas,
    "weworkremotely": fetch_weworkremotely,
}


def compile_keyword(pattern: str) -> re.Pattern[str]:
    escaped = re.escape(pattern.strip().lower())
    escaped = escaped.replace(r"\ ", r"[\s\-_/]+")
    return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")


def matches_any(text: str, patterns: list[re.Pattern[str]]) -> bool:
    return any(pattern.search(text) for pattern in patterns)


def location_ok(location: str, config: dict) -> bool:
    if config.get("location_mode", "all") == "all":
        return True
    text = location.lower().strip()
    if not text or text in {"remote", "-"}:
        return True
    allowed = [str(item).lower() for item in config.get("allowed_location_keywords", [])]
    blocked = [str(item).lower() for item in config.get("blocked_location_keywords", [])]
    if any(keyword in text for keyword in allowed):
        return True
    if any(keyword in text for keyword in blocked):
        return False
    return False


def age_ok(posted: str, max_age_days: int) -> bool:
    if max_age_days <= 0 or not posted:
        return True
    parsed = parse_datetime(posted)
    if not parsed:
        return True
    return parsed >= datetime.now(timezone.utc) - timedelta(days=max_age_days)


def job_haystack(job: dict) -> str:
    return job["title"].lower()


def load_seen() -> dict[str, str]:
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_seen(seen: dict[str, str]) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=180)).isoformat()
    pruned = {key: value for key, value in seen.items() if value >= cutoff}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SEEN_FILE.write_text(
        json.dumps(pruned, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def load_pool() -> dict[str, dict]:
    try:
        data = json.loads(POOL_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_pool(pool: dict[str, dict], now: datetime, config: dict) -> list[dict]:
    retention = max(int(config.get("max_age_days", 0) or 0), 30)
    cutoff = now - timedelta(days=retention)
    kept: dict[str, dict] = {}
    for job_id, job in pool.items():
        if not isinstance(job, dict):
            continue
        posted = parse_datetime(job.get("posted"))
        first_seen = parse_datetime(job.get("first_seen"))
        if posted and posted < cutoff:
            continue
        if not posted and first_seen and first_seen < cutoff:
            continue
        kept[job_id] = job
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    POOL_FILE.write_text(
        json.dumps(kept, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return list(kept.values())


def dedupe_jobs(jobs: list[dict]) -> list[dict]:
    result: list[dict] = []
    seen_companies: set[tuple[str, str]] = set()
    seen_ids: set[str] = set()
    for job in jobs:
        key = (job["company"].lower(), job["title"].lower())
        if key in seen_companies or job["id"] in seen_ids:
            continue
        seen_companies.add(key)
        seen_ids.add(job["id"])
        result.append(job)
    return result


def md_escape(value: object) -> str:
    return clean_text(value, 200).replace("|", r"\|")


def posted_label(job: dict) -> str:
    parsed = parse_datetime(job.get("posted"))
    if not parsed:
        return "-"
    return parsed.astimezone(WIB).strftime("%d %b %H:%M WIB")


def job_row(job: dict, is_new: bool = False) -> str:
    prefix = "NEW " if is_new else ""
    title = f"[{md_escape(job['title'])}]({job['url']})"
    return (
        f"| {prefix}{title} | {md_escape(job['company'])} "
        f"| {md_escape(job['location'])} | {md_escape(job['salary'] or '-')} "
        f"| {md_escape(job['source'])} | {posted_label(job)} |"
    )


def render_markdown(
    matched: list[dict],
    new_jobs: list[dict],
    config: dict,
    source_counts: dict[str, int],
    errors: list[str],
) -> str:
    now = datetime.now(WIB)
    new_ids = {job["id"] for job in new_jobs}
    keywords = ", ".join(config.get("keywords", [])) or "semua"
    lines = [
        "# Remote Jobs - Auto Update",
        "",
        "Daftar lowongan remote yang diambil otomatis dari beberapa job board,",
        "lalu difilter sesuai profil di `config/job-search.json`.",
        "",
        f"**Terakhir update:** {now.strftime('%d %b %Y %H:%M WIB')}  ",
        f"**Baru:** {len(new_jobs)} | **Total match:** {len(matched)}  ",
        f"**Sumber:** {', '.join(f'{name} ({count})' for name, count in source_counts.items())}",
        "",
        "> Mau ubah lowongan yang dicari? Edit `config/job-search.json`",
        "> (keywords, lokasi, umur lowongan, sumber). Perubahan otomatis dipakai",
        "> pada jadwal berikutnya.",
        "",
    ]
    if errors:
        lines.extend(
            [
                "**Catatan:** sebagian sumber gagal diakses: "
                + "; ".join(errors),
                "",
            ]
        )

    lines.extend(["## Baru", ""])
    if new_jobs:
        lines.append("| Lowongan | Perusahaan | Lokasi | Gaji | Sumber | Diposting |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        lines.extend(job_row(job, True) for job in new_jobs)
    else:
        lines.append("Belum ada lowongan baru pada pengecekan ini.")

    lines.extend(["", "## Semua Match", ""])
    if matched:
        lines.append("| Lowongan | Perusahaan | Lokasi | Gaji | Sumber | Diposting |")
        lines.append("| --- | --- | --- | --- | --- | --- |")
        lines.extend(job_row(job, job["id"] in new_ids) for job in matched)
    else:
        lines.append("Belum ada lowongan yang cocok dengan filter saat ini.")

    lines.extend(
        [
            "",
            "## Filter Aktif",
            "",
            f"- Keyword: `{keywords}`",
            f"- Lokasi: `{config.get('location_mode', 'all')}`",
            f"- Umur maksimal: `{config.get('max_age_days', 0)} hari`",
            f"- Maksimal hasil: `{config.get('max_results', 100)}`",
            "",
            "Dibuat oleh `scripts/job_search.py` via GitHub Actions.",
            "",
        ]
    )
    return "\n".join(lines)


def telegram_escape(value: object) -> str:
    return html.escape(clean_text(value, 250), quote=False)


def send_telegram(new_jobs: list[dict], config: dict) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    settings = config.get("telegram", {})
    if not token or not chat_id or not settings.get("enabled", True) or not new_jobs:
        return False

    max_jobs = int(settings.get("max_jobs", 15))
    blocks = [
        f"<b>Loker Remote - {len(new_jobs)} baru</b>\n"
        "Filter: Indonesia-friendly, teknologi\n"
    ]
    for job in new_jobs[:max_jobs]:
        salary = (
            f" | {telegram_escape(job['salary'])}" if job.get("salary") else ""
        )
        blocks.append(
            f'\n<a href="{html.escape(job["url"], quote=True)}">'
            f"{telegram_escape(job['title'])}</a>\n"
            f"{telegram_escape(job['company'])} | "
            f"{telegram_escape(job['location'])}{salary}"
        )
    if len(new_jobs) > max_jobs:
        blocks.append(f"\n... +{len(new_jobs) - max_jobs} lainnya di JOBS.md")

    chunks: list[str] = []
    current = ""
    for block in blocks:
        if current and len(current) + len(block) > 3800:
            chunks.append(current)
            current = ""
        current += block
    if current:
        chunks.append(current)

    sent = 0
    for chunk in chunks:
        try:
            status = http_post_json(
                f"https://api.telegram.org/bot{token}/sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )
            if status == 200:
                sent += 1
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"WARN telegram: {exc}", file=sys.stderr)
        time.sleep(1)
    return sent == len(chunks) and sent > 0


def send_ntfy(new_jobs: list[dict], config: dict) -> bool:
    settings = config.get("ntfy", {})
    topic = os.environ.get("NTFY_TOPIC", "").strip() or str(
        settings.get("topic", "")
    ).strip()
    if not topic or not settings.get("enabled", False) or not new_jobs:
        return False
    lines = [f"{len(new_jobs)} lowongan remote baru:"]
    for job in new_jobs[:10]:
        lines.append(f"- {job['title']} @ {job['company']} ({job['location']})")
    lines.append(f"Detail: {config.get('repo_url', 'JOBS.md')}")
    try:
        status = http_post_json(
            "https://ntfy.sh",
            {
                "topic": topic,
                "title": f"Loker remote: {len(new_jobs)} baru",
                "message": "\n".join(lines),
                "tags": ["briefcase"],
            },
        )
        return status == 200
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"WARN ntfy: {exc}", file=sys.stderr)
        return False


def write_step_summary(
    matched: list[dict],
    new_jobs: list[dict],
    source_counts: dict[str, int],
    errors: list[str],
) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not path:
        return
    lines = [
        "### Remote job search",
        "",
        f"- Total fetched: {sum(source_counts.values())}",
        f"- Matched: {len(matched)}",
        f"- New: {len(new_jobs)}",
        f"- Sources: {', '.join(f'{k}={v}' for k, v in source_counts.items())}",
    ]
    if errors:
        lines.append(f"- Errors: {'; '.join(errors)}")
    if new_jobs:
        lines.extend(["", "**New jobs:**"])
        lines.extend(f"- [{job['title']}]({job['url']}) - {job['company']}" for job in new_jobs[:10])
    Path(path).write_text("\n".join(lines) + "\n", encoding="utf-8")


def passes_filters(
    job: dict,
    *,
    include_patterns: list[re.Pattern[str]],
    exclude_patterns: list[re.Pattern[str]],
    title_exclude_patterns: list[re.Pattern[str]],
    require_keyword: bool,
    config: dict,
    max_age_days: int,
    min_salary: float,
) -> bool:
    haystack = job_haystack(job)
    if require_keyword and include_patterns and not matches_any(
        haystack, include_patterns
    ):
        return False
    if exclude_patterns and matches_any(haystack, exclude_patterns):
        return False
    if title_exclude_patterns and matches_any(
        job["title"].lower(), title_exclude_patterns
    ):
        return False
    if not age_ok(job.get("posted", ""), max_age_days):
        return False
    if not location_ok(job.get("location", ""), config):
        return False
    salary_min = job.get("salary_min_usd")
    if min_salary and salary_min is not None and salary_min < min_salary:
        return False
    return True


def main() -> int:
    config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    include_patterns = [
        compile_keyword(keyword)
        for keyword in config.get("keywords", [])
        if str(keyword).strip()
    ]
    exclude_patterns = [
        compile_keyword(keyword)
        for keyword in config.get("exclude_keywords", [])
        if str(keyword).strip()
    ]
    title_exclude_patterns = [
        compile_keyword(keyword)
        for keyword in config.get("title_exclude_keywords", [])
        if str(keyword).strip()
    ]
    require_keyword = bool(config.get("require_keyword_match", True))

    all_jobs: list[dict] = []
    source_counts: dict[str, int] = {}
    errors: list[str] = []
    enabled_sources = config.get("sources", {})
    for name, fetcher in FETCHERS.items():
        if not enabled_sources.get(name, True):
            continue
        try:
            fetched = fetcher()
            all_jobs.extend(fetched)
            source_counts[name] = len(fetched)
            print(f"OK {name}: {len(fetched)} jobs")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
            source_counts[name] = 0
            print(f"WARN {name}: {exc}", file=sys.stderr)

    if not all_jobs:
        print("ERROR: tidak ada job yang berhasil diambil", file=sys.stderr)
        return 1

    max_age_days = int(config.get("max_age_days", 0) or 0)
    min_salary = float(config.get("min_salary_usd", 0) or 0)
    filter_kwargs = {
        "include_patterns": include_patterns,
        "exclude_patterns": exclude_patterns,
        "title_exclude_patterns": title_exclude_patterns,
        "require_keyword": require_keyword,
        "config": config,
        "max_age_days": max_age_days,
        "min_salary": min_salary,
    }

    current_matches = [
        job for job in all_jobs if passes_filters(job, **filter_kwargs)
    ]
    current_matches.sort(key=lambda item: item.get("posted") or "", reverse=True)
    current_matches = dedupe_jobs(current_matches)

    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    seen = load_seen()
    new_jobs = [job for job in current_matches if job["id"] not in seen]
    for job in current_matches:
        seen.setdefault(job["id"], now_iso)
    save_seen(seen)

    pool = load_pool()
    valid_pool: dict[str, dict] = {}
    for job_id, job in pool.items():
        if not isinstance(job, dict) or "id" not in job:
            continue
        if passes_filters(job, **filter_kwargs):
            valid_pool[job_id] = job
    for job in current_matches:
        existing = valid_pool.get(job["id"])
        merged = dict(job)
        merged["first_seen"] = (
            existing.get("first_seen", now_iso) if existing else now_iso
        )
        valid_pool[job["id"]] = merged

    max_results = int(config.get("max_results", 100) or 100)
    matched = save_pool(valid_pool, now, config)
    matched.sort(key=lambda item: item.get("posted") or "", reverse=True)
    matched = dedupe_jobs(matched)[:max_results]

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LATEST_FILE.write_text(
        json.dumps(
            {
                "updated": now_iso,
                "count": len(matched),
                "new": len(new_jobs),
                "jobs": matched,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    OUTPUT_FILE.write_text(
        render_markdown(matched, new_jobs, config, source_counts, errors),
        encoding="utf-8",
    )

    telegram_sent = send_telegram(new_jobs, config)
    ntfy_sent = send_ntfy(new_jobs, config)
    write_step_summary(matched, new_jobs, source_counts, errors)

    print(
        f"DONE total={sum(source_counts.values())} matched={len(matched)} "
        f"new={len(new_jobs)} telegram={telegram_sent} ntfy={ntfy_sent}"
    )
    if errors:
        print(f"ERRORS: {'; '.join(errors)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
