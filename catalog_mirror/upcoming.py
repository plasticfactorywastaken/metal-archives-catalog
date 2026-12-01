"""A small public release-calendar feed, separate from Metal-Archives identity.

Read only the publisher's robots.txt and one fixed WordPress post. No artwork,
linked pages, songs, forums, authentication, redirects or bypass retries. Store
factual calendar metadata and a response hash, never the source HTML itself.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import email.utils
import hashlib
import http.client
from html.parser import HTMLParser
import json
import math
import re
import time
import unicodedata
import urllib.error
import urllib.request
import urllib.robotparser

from .store import utcnow

SOURCE = "Heavy Music HQ"
SOURCE_URL = "https://heavymusichq.com/heavy-metal-album-release-calendar/"
ROBOTS_URL = "https://heavymusichq.com/robots.txt"
API_URL = "https://heavymusichq.com/wp-json/wp/v2/posts/24?_fields=id,modified_gmt,link,content.rendered"
USER_AGENT = "MetalCatalogMirror/1.0 (+https://github.com/plasticfactorywastaken/metal-archives-catalog)"
MAX_BYTES = 4_000_000
CHECKPOINT = "upcoming_feed"
COOLDOWN_CHECKPOINT = "upcoming_feed_cooldown"


class UpcomingError(RuntimeError):
    pass


class UpcomingBlocked(UpcomingError):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise UpcomingBlocked("Calendar redirect refused; no alternate URL attempted")


class CalendarClient:
    def __init__(self, settings=None, opener=None, clock=time.monotonic, sleep=time.sleep):
        settings = settings or {}
        self.user_agent = settings.get("user_agent") or USER_AGENT
        self.interval = max(8.0, float(settings.get("request_interval_seconds", 8)))
        self.timeout = min(60.0, max(1.0, float(settings.get("request_timeout_seconds", 25))))
        self.seconds = max(1.0, float(settings.get("upcoming_feed_seconds", 120)))
        self.opener = opener or urllib.request.build_opener(_NoRedirect())
        self.clock, self.sleep = clock, sleep
        self.last_request = None
        self.requests = 0

    def _request(self, url, deadline, expected_type):
        if url not in {ROBOTS_URL, API_URL}:
            raise UpcomingBlocked("Calendar URL is outside the fixed public endpoint allowlist")
        if self.last_request is not None:
            delay = max(0, self.interval - (self.clock() - self.last_request))
            if self.clock() + delay >= deadline:
                raise UpcomingError("Calendar time budget expired before request")
            if delay:
                self.sleep(delay)
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise UpcomingError("Calendar time budget expired")
        self.last_request = self.clock()
        self.requests += 1
        request = urllib.request.Request(url, headers={"User-Agent": self.user_agent,
            "Accept": "application/json,text/plain", "Accept-Encoding": "identity"})
        try:
            with self.opener.open(request, timeout=min(self.timeout, remaining)) as response:
                if response.geturl() != url:
                    raise UpcomingBlocked("Calendar response URL changed; redirect refused")
                if response.status != 200:
                    raise UpcomingError(f"Calendar returned HTTP {response.status}")
                content_type = response.headers.get("Content-Type", "").lower()
                if expected_type not in content_type:
                    raise UpcomingError("Calendar response has an unexpected content type")
                if response.headers.get("Content-Encoding", "identity").lower() not in {"", "identity"}:
                    raise UpcomingError("Unexpected compressed calendar response")
                length = response.headers.get("Content-Length")
                if length and int(length) > MAX_BYTES:
                    raise UpcomingError("Calendar response exceeds four MB")
                chunks, size = [], 0
                while True:
                    if self.clock() >= deadline:
                        raise UpcomingError("Calendar time budget expired while reading response")
                    chunk = response.read(min(65536, MAX_BYTES - size + 1))
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise UpcomingError("Calendar response exceeds four MB")
                    chunks.append(chunk)
                body = b"".join(chunks)
                if length and int(length) != len(body):
                    raise UpcomingError("Calendar response was incomplete")
                lower = body[:100000].lower()
                if any(marker in lower for marker in (b"cf-chl-", b"challenge-platform", b"g-recaptcha", b"hcaptcha", b"verify you are human")):
                    raise UpcomingBlocked("Calendar challenge detected; host stopped without retries")
                return body
        except urllib.error.HTTPError as exc:
            if exc.code in {401, 403, 429}:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                raise UpcomingBlocked(f"Calendar HTTP {exc.code}; no retry or bypass attempted", retry_after) from None
            raise UpcomingError(f"Calendar HTTP {exc.code}; no retry attempted") from None
        except (urllib.error.URLError, http.client.IncompleteRead, TimeoutError, OSError) as exc:
            raise UpcomingError(f"Calendar request failed: {type(exc).__name__}") from None
        except ValueError:
            raise UpcomingError("Calendar response has invalid length metadata") from None

    def fetch(self):
        deadline = self.clock() + self.seconds
        robots = self._request(ROBOTS_URL, deadline, "text/plain")
        robots_text = robots.decode("utf-8-sig", "replace")
        if not re.search(r"(?im)^\s*user-agent\s*:\s*[^\s#]+", robots_text) or "<html" in robots_text.lower() or "<!doctype" in robots_text.lower():
            raise UpcomingError("robots.txt is malformed; calendar request refused")
        parser = urllib.robotparser.RobotFileParser(ROBOTS_URL)
        parser.parse(robots_text.splitlines())
        if not parser.can_fetch(self.user_agent, API_URL):
            raise UpcomingBlocked("robots.txt disallows the calendar endpoint")
        delay = parser.crawl_delay(self.user_agent)
        if delay:
            self.interval = max(self.interval, float(delay))
        rate = parser.request_rate(self.user_agent)
        if rate and rate.requests:
            self.interval = max(self.interval, rate.seconds / rate.requests)
        body = self._request(API_URL, deadline, "json")
        try:
            document = json.loads(body)
        except (ValueError, UnicodeError):
            raise UpcomingError("Calendar endpoint returned invalid JSON") from None
        return document, hashlib.sha256(body).hexdigest()


class _CalendarText(HTMLParser):
    """Keep line boundaries and emphasis metadata; ignore embedded active/media tags."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines, self.parts = [], []
        self.emphasis = 0
        self.ignored = 0

    def flush(self):
        text = "".join(value for value, _ in self.parts).strip()
        emphasized = "".join(value for value, emph in self.parts if emph).strip()
        if text:
            self.lines.append((text, emphasized))
        self.parts.clear()

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "iframe", "svg", "form"}:
            self.ignored += 1
        if self.ignored:
            return
        if tag in {"p", "div", "br", "h1", "h2", "h3", "h4", "li"}:
            self.flush()
        if tag in {"em", "i"}:
            self.emphasis += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "iframe", "svg", "form"}:
            self.ignored = max(0, self.ignored - 1)
            return
        if self.ignored:
            return
        if tag in {"p", "div", "h1", "h2", "h3", "h4", "li"}:
            self.flush()
        if tag in {"em", "i"}:
            self.emphasis = max(0, self.emphasis - 1)

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append((data, bool(self.emphasis)))


def _canonical(value):
    return " ".join(unicodedata.normalize("NFC", value).split()).casefold()


def stable_calendar_id(band_name, title):
    return "hmq:" + hashlib.sha256((_canonical(band_name) + "\0" + _canonical(title)).encode("utf-8")).hexdigest()


def _label_suffix(value):
    if not value.endswith(")"):
        raise ValueError("missing_label_suffix")
    depth = 0
    for index in range(len(value) - 1, -1, -1):
        if value[index] == ")":
            depth += 1
        elif value[index] == "(":
            depth -= 1
            if depth == 0:
                title, label = value[:index].strip(), value[index + 1:-1].strip()
                if title and label:
                    return title, label
                break
    raise ValueError("invalid_title_or_label")


def parse_calendar(document):
    """Return factual records and aggregate diagnostics, never article/source HTML."""
    if not isinstance(document, dict) or document.get("id") != 24 or document.get("link") != SOURCE_URL:
        raise UpcomingError("Calendar document identity changed")
    content = document.get("content")
    rendered = content.get("rendered") if isinstance(content, dict) else None
    if not isinstance(rendered, str) or not rendered.strip():
        raise UpcomingError("Calendar document has no public rendered content")
    parser = _CalendarText()
    try:
        parser.feed(rendered)
        parser.flush()
    except Exception:
        raise UpcomingError("Calendar HTML could not be parsed") from None
    records, ambiguous = {}, set()
    diagnostics = {"date_headings": 0, "malformed_entries": 0, "ambiguous_entries": 0,
                   "duplicate_entries": 0, "singles_excluded": 0}
    current_date = None
    for raw, emphasized in parser.lines:
        line = " ".join(raw.split())
        try:
            current_date = datetime.strptime(line, "%B %d, %Y").date().isoformat()
            diagnostics["date_headings"] += 1
            continue
        except ValueError:
            pass
        if current_date is None:
            continue
        separator = next((candidate for candidate in (" – ", " — ", " - ") if candidate in line), None)
        if separator is None:
            if re.fullmatch(r"(?:20[0-9]{2}|TBA|To be announced)", line, re.I) or re.match(r"^(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+[0-9]", line):
                current_date = None
                diagnostics["malformed_entries"] += 1
                continue
            # Link/navigation prose after the calendar is not a catalog entry.
            if emphasized:
                diagnostics["malformed_entries"] += 1
            continue
        try:
            band, rest = line.split(separator, 1)
            description, label = _label_suffix(rest)
            title = " ".join(emphasized.split())
            qualifier = ""
            if title and description.startswith(title):
                qualifier = description[len(title):].strip()
            else:
                title = description
            if not band.strip() or not title or len(band) > 1000 or len(title) > 2000 or len(label) > 1000:
                raise ValueError("invalid_calendar_fields")
            marker = qualifier if emphasized else description
            if re.search(r"\bsingle\s*$", marker, re.I):
                diagnostics["singles_excluded"] += 1
                continue
            release_type = None
            if re.search(r"\bEP\b", qualifier or (description if not emphasized else "")):
                release_type = "EP"
            elif re.search(r"\bre[- ]?release\b|\breissue\b", qualifier, re.I):
                release_type = "Reissue"
            elif re.search(r"\blive\b", qualifier, re.I):
                release_type = "Live"
            elif re.search(r"\bbox\b", qualifier, re.I):
                release_type = "Boxed set"
            identity = stable_calendar_id(band.strip(), title)
            record = {"entity_type": "upcoming", "entity_id": identity, "name": title,
                      "band_name": band.strip(), "label_name": label,
                      "expected_release_date": current_date, "release_year": current_date[:4],
                      "release_description": description, "source_system": SOURCE, "source_url": SOURCE_URL,
                      "source_provider_id": identity, "identity_namespace": "heavy_music_hq",
                      "source_scope": "Heavy metal and hard rock release calendar",
                      "is_upcoming": True, "listing_status": "listed", "lifecycle_status": "upcoming"}
            if release_type:
                record["release_type"] = release_type
            if identity in records:
                if records[identity] == record:
                    diagnostics["duplicate_entries"] += 1
                else:
                    ambiguous.add(identity)
                continue
            records[identity] = record
        except ValueError:
            diagnostics["malformed_entries"] += 1
    for identity in ambiguous:
        records.pop(identity, None)
    diagnostics["ambiguous_entries"] = len(ambiguous)
    if not records or not diagnostics["date_headings"]:
        raise UpcomingError("Calendar has no unambiguous dated album-level entries; previous data retained")
    modified = document.get("modified_gmt")
    try:
        modified = datetime.fromisoformat(modified).replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z") if isinstance(modified, str) else None
    except ValueError:
        modified = None
    diagnostics["source_modified_at"] = modified
    dates = [record["expected_release_date"] for record in records.values()]
    diagnostics.update({"date_min": min(dates), "date_max": max(dates), "source_record_count": len(records)})
    return list(records.values()), diagnostics


def _retry_deadline(value):
    if not value:
        return None
    try:
        seconds = float(value)
        deadline = time.time() + max(0, seconds)
        return deadline if math.isfinite(seconds) and math.isfinite(deadline) else None
    except ValueError:
        try:
            return email.utils.parsedate_to_datetime(value).timestamp()
        except (ValueError, TypeError, OverflowError):
            return None


def run_upcoming_sync(store, settings, run_id=None, today=None):
    """Fetch one independent calendar, optionally participating in a larger run.

    No existing row is removed. Absence only changes listing state after a
    complete, reasonably sized source snapshot. Date passage is not proof of
    release. All records remain pending direct Metal-Archives verification.
    """
    own_run = run_id is None
    run_id = run_id or store.start_run("upcoming_calendar")
    today = today or datetime.now(timezone.utc).date()
    if isinstance(today, str):
        today = date.fromisoformat(today)
    if isinstance(today, datetime):
        today = today.date()
    timestamp = utcnow()
    prior = store.get_checkpoint(CHECKPOINT, {})
    metrics = {"upcoming_feed_source": SOURCE, "upcoming_feed_status": "disabled",
               "upcoming_feed_processed": 0, "upcoming_feed_inserted": 0, "upcoming_feed_updated": 0,
               "upcoming_feed_unchanged": 0, "upcoming_feed_expired": 0, "upcoming_feed_withdrawn": 0,
               "upcoming_feed_failures": 0, "upcoming_feed_count": prior.get("upcoming_count", 0),
               "upcoming_feed_source_count": prior.get("source_record_count", 0),
               "upcoming_feed_date_min": prior.get("date_min"), "upcoming_feed_date_max": prior.get("date_max"),
               "upcoming_feed_checked_at": prior.get("last_success_at"), "upcoming_feed_warnings": []}
    errors = []
    checkpoint = {**prior, "source_system": SOURCE, "source_url": SOURCE_URL, "api_url": API_URL,
                  "attempted_at": timestamp, "non_ma_ids": True, "ma_verification": False}
    if settings.get("upcoming_feed_enabled", True):
        try:
            cooldown = store.get_checkpoint(COOLDOWN_CHECKPOINT, {})
            if cooldown.get("until", 0) > time.time():
                raise UpcomingBlocked("Calendar remains in its saved Retry-After cooldown")
            document, checksum = CalendarClient(settings).fetch()
            records, diagnostics = parse_calendar(document)
            trusted_count = prior.get("trusted_record_count", prior.get("source_record_count", 0)) or 0
            healthy = (not diagnostics["malformed_entries"] and not diagnostics["ambiguous_entries"]
                       and len(records) >= max(1, int(settings.get("upcoming_feed_min_records", 25)))
                       and len(records) >= trusted_count * 0.5)
            warnings = []
            if diagnostics["malformed_entries"]:
                warnings.append("Malformed dated entries were skipped; prior listings retained")
            if diagnostics["ambiguous_entries"]:
                warnings.append("Conflicting artist/title identities were skipped; prior listings retained")
            if not healthy:
                warnings.append("Calendar completeness safeguard prevented withdrawal of prior listings")
            store.add_review("dataset", "heavy_music_hq:calendar", "independent_calendar_unverified", run_id,
                             details={"source": SOURCE, "identity_namespace": "hmq", "ma_verification": False,
                                      "dates": "Publisher states record companies supply dates, subject to change"}, source_url=SOURCE_URL)
            seen = set()
            for record in records:
                seen.add(record["entity_id"])
                expired = date.fromisoformat(record["expected_release_date"]) < today
                record.update({"source_updated_at": diagnostics["source_modified_at"], "source_checked_at": timestamp,
                               "raw_source_ref": API_URL + "#sha256=" + checksum,
                               "is_upcoming": not expired,
                               "lifecycle_status": "date_passed_unconfirmed" if expired else "upcoming"})
                previous = store.get("upcoming", record["entity_id"])
                outcome = store.upsert(record, run_id, source="heavy_music_hq", verified=False, review_pending=False)
                metrics["upcoming_feed_processed"] += 1
                metric = "upcoming_feed_" + outcome
                if metric in metrics:
                    metrics[metric] += 1
                if expired and (not previous or previous.get("lifecycle_status") != "date_passed_unconfirmed"):
                    metrics["upcoming_feed_expired"] += 1
            # Query only this namespace and publisher; never infer absence of MA
            # catalog records or change their provenance.
            existing = store.conn.execute("SELECT entity_id,data_json FROM entities WHERE entity_type='upcoming' AND source_system=? AND entity_id LIKE 'hmq:%'", (SOURCE,)).fetchall()
            for row in existing:
                if row["entity_id"] in seen:
                    continue
                value = json.loads(row["data_json"])
                try:
                    old_date = date.fromisoformat(value.get("expected_release_date", ""))
                except (ValueError, TypeError):
                    continue
                expired = old_date < today
                if not expired and not healthy:
                    continue
                state = "date_passed_unconfirmed" if expired else "withdrawn_from_calendar"
                update = {"entity_type": "upcoming", "entity_id": row["entity_id"], "source_system": SOURCE,
                          "source_url": SOURCE_URL, "source_checked_at": timestamp, "is_upcoming": False,
                          "source_updated_at": diagnostics["source_modified_at"],
                          "raw_source_ref": API_URL + "#sha256=" + checksum,
                          "lifecycle_status": state}
                if not expired:
                    update["listing_status"] = "withdrawn_from_calendar"
                outcome = store.upsert(update, run_id, source="heavy_music_hq", verified=False, review_pending=False)
                metric = "upcoming_feed_" + outcome
                if metric in metrics:
                    metrics[metric] += 1
                if value.get("lifecycle_status") != state:
                    metrics["upcoming_feed_expired" if expired else "upcoming_feed_withdrawn"] += 1
            upcoming_count = store.conn.execute("SELECT COUNT(*) FROM entities WHERE entity_type='upcoming' AND source_system=? AND json_extract(data_json,'$.is_upcoming')=1 AND json_extract(data_json,'$.expected_release_date')>=?", (SOURCE, today.isoformat())).fetchone()[0]
            status = "success" if healthy else "partial"
            checkpoint.update({"status": status, "checked_at": timestamp, "last_success_at": timestamp,
                               "source_modified_at": diagnostics["source_modified_at"], "source_record_count": len(records),
                               "upcoming_count": upcoming_count, "expired_count": metrics["upcoming_feed_expired"],
                               "withdrawn_count": metrics["upcoming_feed_withdrawn"], "parse_warnings": warnings,
                               "parse_diagnostics": diagnostics, "error": None, "date_min": diagnostics["date_min"],
                               "date_max": diagnostics["date_max"], "response_sha256": checksum,
                               "trusted_record_count": len(records) if healthy else trusted_count})
            metrics.update({"upcoming_feed_status": status, "upcoming_feed_count": upcoming_count,
                            "upcoming_feed_source_count": len(records), "upcoming_feed_date_min": diagnostics["date_min"],
                            "upcoming_feed_date_max": diagnostics["date_max"], "upcoming_feed_checked_at": timestamp,
                            "upcoming_feed_warnings": warnings})
        except UpcomingError as exc:
            status = "blocked" if isinstance(exc, UpcomingBlocked) else "error"
            errors.append(str(exc))
            if isinstance(exc, UpcomingBlocked):
                until = _retry_deadline(exc.retry_after)
                if until:
                    store.set_checkpoint(COOLDOWN_CHECKPOINT, {"until": until})
            checkpoint.update({"status": status, "error": str(exc)})
            metrics.update({"upcoming_feed_status": status, "upcoming_feed_failures": 1})
    else:
        checkpoint.update({"status": "disabled", "error": None})
    store.set_checkpoint(CHECKPOINT, checkpoint)
    result = {"run_id": run_id, "processed": metrics["upcoming_feed_processed"],
              "status": "success" if metrics["upcoming_feed_status"] in {"success", "disabled"} else "partial",
              "records_remaining": None, "estimated_coverage": None,
              "estimated_confidence": store.summary().get("verification_ratio"), "error_summary": errors, **metrics}
    if own_run:
        store.finish_run(run_id, **{key: value for key, value in result.items() if key != "run_id"},
                         api_status="not_checked", website_status="not_checked")
    return result
